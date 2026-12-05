import json
from unittest.mock import Mock, patch

from django.conf import settings
from django.contrib.auth.models import User
from django.db import transaction
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from .forms import SignupForm
from .models import NativeNotificationDelivery, NotificationDelivery, PushSubscription
from .services.native_push import register_device


def device_data(identifier):
    return {
        'installation_id': identifier,
        'expo_push_token': f'ExpoPushToken[{identifier}]',
        'platform': 'ios',
    }


@override_settings(WEBPUSH_PUBLIC_KEY='public-test-key', WEBPUSH_PRIVATE_KEY='private-test-key')
class ApprovalNotificationTests(TestCase):
    def setUp(self):
        expo = patch('requests.post')
        web = patch('league.push.webpush')
        self.expo = expo.start()
        self.web = web.start()
        self.addCleanup(expo.stop)
        self.addCleanup(web.stop)
        self.expo.side_effect = self.expo_response
        self.staff = User.objects.create_user('staff', is_staff=True)

    @staticmethod
    def expo_response(url, *, json, timeout):
        response = Mock()
        response.json.return_value = {
            'data': [{'status': 'ok', 'id': f'ticket-{i}'} for i in range(len(json))],
        }
        return response

    def subscribe(self, user):
        register_device(user, device_data(user.username))
        return PushSubscription.objects.create(
            user=user, endpoint=f'https://push.example/{user.username}', p256dh='key', auth='auth',
        )

    def signup(self, channel, username):
        password = 'a-secure-test-password-123'
        data = {
            'display_name': f'Name for {username}',
            'username': username,
            'email': f'{username}@example.com',
        }
        client = Client()
        if channel == 'api':
            return client.post(reverse('api-v1:auth-signup'), {
                **data, 'password': password, 'password_confirm': password, 'agree_to_terms': True,
            }, content_type='application/json')
        return client.post(reverse('signup'), {
            **data, 'password1': password, 'password2': password, 'agree_to_terms': 'on',
        })

    def action(self, channel, user, action='approve'):
        self.client.force_login(self.staff)
        if channel == 'api':
            return self.client.post(
                reverse('api-v1:staff-user-action', args=[user.pk]),
                {'action': action}, content_type='application/json',
            )
        return self.client.post(reverse('user_action', args=[user.pk, action]))

    def test_both_signup_paths_alert_only_active_staff_or_superusers(self):
        superuser = User.objects.create_user('superuser-only', is_superuser=True)
        dual_role = User.objects.create_user('dual-role', is_superuser=True, is_staff=True)
        inactive = User.objects.create_user('inactive-admin', is_staff=True, is_active=False)
        player = User.objects.create_user('ordinary-player')
        player.profile.approved = True
        player.profile.save(update_fields=['approved'])
        for user in (self.staff, superuser, dual_role, inactive, player):
            self.subscribe(user)
        historical = User.objects.create_user('historical-pending')
        expected = (self.staff, superuser, dual_role)

        for channel, status in (('api', 200), ('web', 302)):
            with self.subTest(channel=channel):
                self.expo.reset_mock()
                self.web.reset_mock()
                with self.captureOnCommitCallbacks(execute=True) as callbacks:
                    response = self.signup(channel, f'{channel}-signup')
                    self.expo.assert_not_called()
                    self.web.assert_not_called()
                self.assertEqual(response.status_code, status)
                pending = User.objects.get(username=f'{channel}-signup')
                self.assertFalse(pending.profile.approved)
                event_key = f'user:{pending.pk}:approval-requested'
                self.expo.assert_called_once()
                native_messages = self.expo.call_args.kwargs['json']
                self.assertCountEqual(
                    [message['to'] for message in native_messages],
                    [device_data(user.username)['expo_push_token'] for user in expected],
                )
                for message in native_messages:
                    self.assertIn(pending.first_name, message['body'])
                    self.assertEqual(message['data']['route'], '/admin/players')
                    self.assertEqual(message['data']['event_key'], event_key)
                self.assertCountEqual(
                    [call.kwargs['subscription_info']['endpoint'] for call in self.web.call_args_list],
                    [f'https://push.example/{user.username}' for user in expected],
                )
                for call in self.web.call_args_list:
                    payload = json.loads(call.kwargs['data'])
                    self.assertIn(pending.first_name, payload['body'])
                    self.assertEqual(payload['url'], reverse('control_users'))
                    self.assertEqual(payload['tag'], event_key)
                for callback in callbacks:
                    callback()
                self.expo.assert_called_once()
                self.assertEqual(self.web.call_count, len(expected))

        historical_key = f'user:{historical.pk}:approval-requested'
        self.assertFalse(NativeNotificationDelivery.objects.filter(event_key=historical_key).exists())
        self.assertFalse(NotificationDelivery.objects.filter(event_key=historical_key).exists())

    def test_automatically_approved_signup_does_not_schedule_alerts(self):
        self.subscribe(self.staff)
        save_signup = SignupForm.save

        def save_staff_signup(form):
            user = save_signup(form, commit=False)
            user.is_staff = True
            user.save()
            return user

        with patch.object(SignupForm, 'save', save_staff_signup):
            with self.captureOnCommitCallbacks(execute=True) as callbacks:
                response = self.signup('web', 'already-approved')
        self.assertRedirects(response, reverse('home'), fetch_redirect_response=False)
        self.assertTrue(User.objects.get(username='already-approved').profile.approved)
        self.assertEqual(callbacks, [])

    def test_superuser_without_staff_flag_can_follow_web_alert_and_approve(self):
        self.staff = User.objects.create_user('superuser-manager', is_superuser=True)
        target = User.objects.create_user('approve-from-web-alert')
        self.client.force_login(self.staff)
        self.assertContains(self.client.get(reverse('control_users')), target.username)
        self.assertRedirects(
            self.action('web', target), reverse('control_users'), fetch_redirect_response=False,
        )
        self.assertTrue(User.objects.get(pk=target.pk).profile.approved)

    def test_both_approval_paths_and_staff_promotion_notify_once(self):
        self.subscribe(self.staff)
        for channel, status in (('api', 200), ('web', 302)):
            for action in ('approve', 'toggle_staff'):
                with self.subTest(channel=channel, action=action):
                    self.expo.reset_mock()
                    self.web.reset_mock()
                    target = User.objects.create_user(f'{channel}-{action}')
                    subscription = self.subscribe(target)
                    disabled_data = device_data(f'{target.username}-disabled')
                    disabled = register_device(target, disabled_data)
                    disabled.enabled = False
                    disabled.save(update_fields=['enabled'])
                    with self.captureOnCommitCallbacks(execute=True):
                        response = self.action(channel, target, action)
                        self.expo.assert_not_called()
                        self.web.assert_not_called()
                    self.assertEqual(response.status_code, status)
                    target.profile.refresh_from_db()
                    self.assertTrue(target.profile.approved)
                    self.assertTrue(target.profile.native_notifications_enabled)
                    self.expo.assert_called_once()
                    self.web.assert_called_once()
                    message, = self.expo.call_args.kwargs['json']
                    event_key = f'user:{target.pk}:approved'
                    self.assertEqual(message['to'], device_data(target.username)['expo_push_token'])
                    self.assertEqual(message['title'], 'You’re approved!')
                    self.assertEqual(message['body'], 'Your QueueUp account is ready. Tap to enter the league.')
                    self.assertEqual(message['data']['route'], '/')
                    self.assertEqual(message['data']['event_key'], event_key)
                    self.assertEqual(self.web.call_args.kwargs['subscription_info']['endpoint'], subscription.endpoint)
                    self.assertEqual(json.loads(self.web.call_args.kwargs['data']), {
                        'title': message['title'], 'body': message['body'], 'tag': event_key,
                        'url': reverse('home'),
                    })

                    with self.captureOnCommitCallbacks(execute=True) as callbacks:
                        self.action('web' if channel == 'api' else 'api', target)
                        if action == 'toggle_staff':
                            self.action(channel, target, 'toggle_staff')
                            self.action(channel, target, 'toggle_staff')
                    self.assertEqual(callbacks, [])
                    self.expo.assert_called_once()
                    self.web.assert_called_once()

    def test_approval_respects_native_opt_out_and_preserves_web_push(self):
        target = User.objects.create_user('web-push-only')
        self.subscribe(target)
        target.profile.native_notifications_enabled = False
        target.profile.save(update_fields=['native_notifications_enabled'])
        with self.captureOnCommitCallbacks(execute=True):
            self.action('api', target)
        self.expo.assert_not_called()
        self.web.assert_called_once()
        target.profile.refresh_from_db()
        self.assertFalse(target.profile.native_notifications_enabled)

    def test_updating_approval_flag_for_existing_staff_does_not_notify(self):
        target = User.objects.create_user('existing-staff', is_staff=True)
        target.profile.approved = False
        target.profile.save(update_fields=['approved'])
        with self.captureOnCommitCallbacks(execute=True) as callbacks:
            self.action('api', target)
        target.profile.refresh_from_db()
        self.assertTrue(target.profile.approved)
        self.assertEqual(callbacks, [])

    def test_rolled_back_signup_and_approval_do_not_dispatch(self):
        target = User.objects.create_user('rollback-approval')
        self.subscribe(target)
        self.subscribe(self.staff)
        with self.captureOnCommitCallbacks(execute=True) as callbacks:
            with transaction.atomic():
                self.signup('api', 'rollback-signup')
                self.action('web', target)
                transaction.set_rollback(True)
        self.assertEqual(callbacks, [])
        self.assertFalse(User.objects.filter(username='rollback-signup').exists())
        target.profile.refresh_from_db()
        self.assertFalse(target.profile.approved)

    def test_failed_delivery_does_not_interrupt_signup_approval_or_other_channel(self):
        target = User.objects.create_user('delivery-failure')
        self.subscribe(target)
        self.subscribe(self.staff)
        with patch('league.services.membership.send_push', side_effect=RuntimeError('delivery failed')):
            with self.assertLogs('django.test', level='ERROR'):
                with self.captureOnCommitCallbacks(execute=True):
                    signup = self.signup('api', 'signup-with-delivery-failure')
                    approval = self.action('api', target)
        self.assertEqual(signup.status_code, 200)
        self.assertEqual(approval.status_code, 200)
        self.assertTrue(User.objects.filter(username='signup-with-delivery-failure').exists())
        target.profile.refresh_from_db()
        self.assertTrue(target.profile.approved)
        self.assertEqual(self.expo.call_count, 2)


class PendingNativePushTests(TestCase):
    endpoints = (
        'native-push-prompt', 'mobile-push-register', 'mobile-push-status',
        'mobile-push-unregister', 'mobile-push-disable',
    )

    def setUp(self):
        self.pending = User.objects.create_user('pending')
        self.client = Client(enforce_csrf_checks=True)
        self.client.force_login(self.pending)
        self.device = device_data('pending-install')

    def post(self, name, data=None, *, csrf=True, args=None):
        headers = {}
        if csrf:
            self.client.get(reverse('api-v1:auth-csrf'))
            headers['X-CSRFToken'] = self.client.cookies[settings.CSRF_COOKIE_NAME].value
        return self.client.post(
            reverse(f'api-v1:{name}', args=args), data or {}, content_type='application/json',
            headers=headers,
        )

    def state(self):
        response = self.client.get(reverse('api-v1:onboarding'))
        self.assertEqual(response.status_code, 200)
        return response.json()['data']

    def result(self, name, data=None):
        response = self.post(name, data)
        self.assertEqual(response.status_code, 200)
        return response.json()['data']

    def test_register_and_acknowledge_pending_then_keep_state_after_approval(self):
        state = self.state()
        self.assertFalse(state['native_push_prompt_seen'])
        self.assertFalse(state['native_notifications_enabled'])

        self.assertTrue(self.result('mobile-push-register', self.device)['device']['enabled'])
        self.assertTrue(self.result('mobile-push-status', self.device)['registered'])
        self.assertTrue(self.result('native-push-prompt')['native_push_prompt_seen'])
        self.pending.profile.refresh_from_db()
        self.assertTrue(self.pending.profile.native_notifications_enabled)
        self.assertIsNotNone(self.pending.profile.native_push_prompt_seen_at)
        state = self.state()
        self.assertTrue(state['native_push_prompt_seen'])
        self.assertTrue(state['native_notifications_enabled'])

        staff = User.objects.create_user('approver', is_staff=True)
        client = Client()
        client.force_login(staff)
        response = client.post(
            reverse('api-v1:staff-user-action', args=[self.pending.pk]),
            {'action': 'approve'}, content_type='application/json',
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.state(), state)

    def test_pending_unregister_preserves_preference_and_disable_turns_it_off(self):
        self.result('mobile-push-register', self.device)
        self.assertTrue(self.result('mobile-push-unregister', self.device)['removed'])
        self.assertFalse(self.result('mobile-push-status', self.device)['registered'])
        self.assertTrue(self.state()['native_notifications_enabled'])

        self.result('mobile-push-register', self.device)
        self.assertTrue(self.result('mobile-push-disable', self.device)['disabled'])
        self.assertFalse(self.result('mobile-push-status', self.device)['registered'])
        self.assertFalse(self.state()['native_notifications_enabled'])

    def test_pending_cannot_check_or_disable_another_users_device(self):
        other = User.objects.create_user('device-owner')
        device = register_device(other, device_data('other-install'))
        data = {'expo_push_token': device.expo_push_token}
        self.assertFalse(self.result('mobile-push-status', data)['registered'])
        self.assertFalse(self.result('mobile-push-unregister', data)['removed'])
        self.assertFalse(self.result('mobile-push-disable', data)['disabled'])
        device.refresh_from_db()
        other.profile.refresh_from_db()
        self.assertEqual(device.user, other)
        self.assertTrue(device.enabled)
        self.assertTrue(other.profile.native_notifications_enabled)

    def test_pending_post_endpoints_still_require_csrf(self):
        for endpoint in self.endpoints:
            with self.subTest(endpoint=endpoint):
                self.assertEqual(self.post(endpoint, self.device, csrf=False).status_code, 403)

    def test_push_endpoints_require_an_active_authenticated_user(self):
        self.client.logout()
        self.assert_push_endpoints_require_authentication()

        inactive = User.objects.create_user('inactive', is_active=False)
        self.client.force_login(inactive)
        self.assert_push_endpoints_require_authentication()

    def assert_push_endpoints_require_authentication(self):
        for endpoint in self.endpoints:
            with self.subTest(endpoint=endpoint):
                self.assertEqual(self.post(endpoint, self.device).status_code, 401)
        self.assertEqual(self.client.get(reverse('api-v1:onboarding')).status_code, 401)

    def test_pending_cannot_use_normal_app_features(self):
        self.assertRedirects(
            self.client.get(reverse('home')), reverse('waiting_approval'),
            fetch_redirect_response=False,
        )
        self.assertEqual(self.client.get(reverse('api-v1:leaderboard')).status_code, 403)
        self.assertEqual(self.post('submission-rules').status_code, 403)
        self.assertEqual(self.post('staff-user-action', {'action': 'approve'}, args=[self.pending.pk]).status_code, 403)
