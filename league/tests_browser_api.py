from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.utils import timezone

from league.models import PushSubscription, Season, SeasonWelcome
from league.push import send_push


WEB_ORIGIN = 'https://app.playqueueup.com'
API_HOST = 'api.playqueueup.com'


@override_settings(
    ALLOWED_HOSTS=[API_HOST],
    CORS_ALLOWED_ORIGINS=[WEB_ORIGIN],
    CSRF_TRUSTED_ORIGINS=[WEB_ORIGIN],
    SESSION_COOKIE_SECURE=True,
    CSRF_COOKIE_SECURE=True,
)
class BrowserApiTests(TestCase):
    def setUp(self):
        self.browser = Client(enforce_csrf_checks=True, HTTP_HOST=API_HOST)
        self.user = get_user_model().objects.create_user('browser', password='test-password')

    def test_allowed_origin_can_log_in_and_read_its_session(self):
        csrf = self.browser.get('/api/v1/auth/csrf/', secure=True, HTTP_ORIGIN=WEB_ORIGIN)
        self.assertEqual(csrf['Access-Control-Allow-Origin'], WEB_ORIGIN)
        self.assertEqual(csrf['Access-Control-Allow-Credentials'], 'true')
        token = csrf.json()['data']['csrf_token']

        response = self.browser.post(
            '/api/v1/auth/login/',
            {'identifier': self.user.username, 'password': 'test-password'},
            content_type='application/json',
            secure=True,
            HTTP_ORIGIN=WEB_ORIGIN,
            HTTP_X_CSRFTOKEN=token,
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Access-Control-Allow-Origin'], WEB_ORIGIN)
        session_cookie = response.cookies['sessionid']
        self.assertTrue(session_cookie['secure'])
        self.assertEqual(session_cookie['domain'], '')

        session = self.browser.get('/api/v1/session/', secure=True, HTTP_ORIGIN=WEB_ORIGIN)
        self.assertEqual(session.json()['data']['user']['username'], self.user.username)

    def test_raw_profile_upload_preflight(self):
        response = self.browser.options(
            '/api/v1/profile/picture/',
            secure=True,
            HTTP_ORIGIN=WEB_ORIGIN,
            HTTP_ACCESS_CONTROL_REQUEST_METHOD='POST',
            HTTP_ACCESS_CONTROL_REQUEST_HEADERS=(
                'content-type,x-csrftoken,x-queueup-raw-upload,x-queueup-filename'
            ),
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Access-Control-Allow-Origin'], WEB_ORIGIN)
        self.assertEqual(response['Access-Control-Allow-Credentials'], 'true')
        headers = response['Access-Control-Allow-Headers'].split(', ')
        self.assertIn('x-csrftoken', headers)
        self.assertIn('x-queueup-raw-upload', headers)
        self.assertIn('x-queueup-filename', headers)

    def test_browser_can_acknowledge_the_displayed_season(self):
        now = timezone.now()
        season = Season.objects.create(
            name='Welcome', starts_at=now, ends_at=now + timedelta(days=1),
        )
        url = f'/api/seasons/{season.pk}/welcome-seen/'
        args = {'secure': True, 'HTTP_ORIGIN': WEB_ORIGIN}
        preflight = self.browser.options(
            url,
            HTTP_ACCESS_CONTROL_REQUEST_METHOD='POST',
            HTTP_ACCESS_CONTROL_REQUEST_HEADERS='x-csrftoken',
            **args,
        )
        self.assertEqual(preflight.status_code, 200)
        self.assertEqual(preflight['Access-Control-Allow-Origin'], WEB_ORIGIN)
        self.assertEqual(preflight['Access-Control-Allow-Credentials'], 'true')

        self.user.profile.approved = True
        self.user.profile.save(update_fields=['approved'])
        self.browser.force_login(self.user)
        self.assertEqual(self.browser.post(url, **args).status_code, 403)
        token = self.browser.get('/api/v1/auth/csrf/', **args).json()['data']['csrf_token']
        result = self.browser.post(url, HTTP_X_CSRFTOKEN=token, **args)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result['Access-Control-Allow-Origin'], WEB_ORIGIN)
        self.assertTrue(SeasonWelcome.objects.filter(user=self.user, season=season).exists())

    def test_cors_is_scoped_to_configured_origins_and_paths(self):
        for path, origin in (
            ('/api/v1/auth/csrf/', 'https://other.playqueueup.com'),
            ('/login/', WEB_ORIGIN),
        ):
            with self.subTest(path=path, origin=origin):
                response = self.browser.get(path, secure=True, HTTP_ORIGIN=origin)
                self.assertNotIn('Access-Control-Allow-Origin', response)
                self.assertNotIn('Access-Control-Allow-Credentials', response)

    def test_trusted_browser_origin_still_requires_csrf_token(self):
        response = self.browser.post(
            '/api/v1/auth/login/',
            {},
            content_type='application/json',
            secure=True,
            HTTP_ORIGIN=WEB_ORIGIN,
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response['Access-Control-Allow-Origin'], WEB_ORIGIN)

    def test_legacy_password_reset_redirect_is_accessible_to_web(self):
        csrf = self.browser.get('/api/v1/auth/csrf/', secure=True, HTTP_ORIGIN=WEB_ORIGIN)
        token = csrf.json()['data']['csrf_token']
        response = self.browser.post(
            '/password-reset/',
            'email=unknown%40example.com',
            content_type='application/x-www-form-urlencoded',
            secure=True,
            HTTP_ORIGIN=WEB_ORIGIN,
            HTTP_X_CSRFTOKEN=token,
        )
        self.assertRedirects(response, '/password-reset/sent/', fetch_redirect_response=False)
        self.assertEqual(response['Access-Control-Allow-Origin'], WEB_ORIGIN)
        sent = self.browser.get('/password-reset/sent/', secure=True, HTTP_ORIGIN=WEB_ORIGIN)
        self.assertEqual(sent.status_code, 200)
        self.assertEqual(sent['Access-Control-Allow-Origin'], WEB_ORIGIN)

    @override_settings(WEBPUSH_PUBLIC_KEY='public-key', WEBPUSH_PRIVATE_KEY='private-key')
    @patch('league.push.webpush')
    def test_expo_web_subscription_only_receives_events_from_its_opt_in(self, deliver):
        self.browser.force_login(self.user)
        args = {'secure': True, 'HTTP_ORIGIN': WEB_ORIGIN}
        token = self.browser.get('/api/v1/auth/csrf/', **args).json()['data']['csrf_token']
        endpoint = 'https://push.example/expo-web'
        payload = {'client': 'expo-web', 'endpoint': endpoint, 'keys': {'p256dh': 'key', 'auth': 'auth'}}
        changes = {**args, 'HTTP_X_CSRFTOKEN': token, 'content_type': 'application/json'}
        url = '/api/v1/push/subscriptions/'
        self.assertEqual(self.browser.post(url, payload, **changes).status_code, 201)
        subscription = PushSubscription.objects.get(endpoint=endpoint)
        self.assertIsNotNone(subscription.expo_web_enabled_at)
        self.assertTrue(self.browser.get('/api/v1/notifications/', **args).json()['data']['expo_web_push_supported'])

        self.assertEqual(self.browser.post(url, payload, **changes).status_code, 201)
        self.assertEqual(
            PushSubscription.objects.get(endpoint=endpoint).expo_web_enabled_at,
            subscription.expo_web_enabled_at,
        )
        legacy = PushSubscription.objects.create(
            user=self.user, endpoint='https://push.example/legacy', p256dh='key', auth='auth',
        )
        audience = PushSubscription.objects.all()
        send_push(audience, 'old-round', 'Old round', 'Old results', event_at=timezone.now() - timedelta(days=1))
        self.assertEqual([call.kwargs['subscription_info']['endpoint'] for call in deliver.call_args_list], [legacy.endpoint])
        deliver.reset_mock()
        send_push(audience, 'new-round', 'New round', 'New results', event_at=timezone.now())
        self.assertCountEqual(
            [call.kwargs['subscription_info']['endpoint'] for call in deliver.call_args_list],
            [legacy.endpoint, endpoint],
        )
        removed = self.browser.delete(url, {'endpoint': endpoint}, **changes)
        self.assertTrue(removed.json()['data']['removed'])
        self.assertTrue(PushSubscription.objects.filter(pk=legacy.pk).exists())
