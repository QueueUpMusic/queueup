from html import escape
from urllib.parse import parse_qs, urlsplit

from django.contrib.auth import get_user_model
from django.core import mail
from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from django.urls import reverse


@override_settings(EXPO_WEB_ORIGIN='https://app.example.com')
class ExpoAccountTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = get_user_model().objects.create_user(
            username='account-test', email='person@example.com', password='original password',
        )

    def post(self, endpoint, payload, client=None, **headers):
        return (client or self.client).post(
            reverse(f'api-v1:{endpoint}'), payload, content_type='application/json', **headers,
        )

    def test_reset_uses_expo_link_and_consumes_token(self):
        request = self.post('password-reset-request', {'email': self.user.email})
        unknown = self.post('password-reset-request', {'email': 'unknown@example.com'})
        self.assertEqual(request.json(), unknown.json())
        self.assertEqual(len(mail.outbox), 1)
        link = next(line for line in mail.outbox[0].body.splitlines() if line.startswith('https://'))
        html = mail.outbox[0].alternatives[0]
        self.assertEqual(html.mimetype, 'text/html')
        self.assertIn(f'href="{escape(link, quote=True)}"', html.content)
        self.assertIn('return to the app afterward', html.content)
        self.assertIn('/static/league/apple-touch-icon-v5.5.4.png', html.content)
        self.assertIn('name="color-scheme" content="dark"', html.content)
        url = urlsplit(link)
        self.assertEqual(url.netloc, 'app.example.com')
        self.assertEqual(url.path, '/reset-password')
        self.assertEqual(url.query, '')
        params = {key: values[0] for key, values in parse_qs(url.fragment).items()}
        payload = {**params, 'password': 'a different password', 'password_confirm': 'mismatch'}
        self.assertEqual(self.post('password-reset-confirm', payload).status_code, 400)
        payload['password_confirm'] = payload['password']
        self.assertEqual(self.post('password-reset-confirm', payload).status_code, 200)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(payload['password']))
        self.assertEqual(
            self.post('password-reset-confirm', payload).json()['error']['code'], 'invalid_reset_link',
        )

    def test_pending_user_can_delete_only_the_signed_in_account_with_csrf(self):
        other = get_user_model().objects.create_user(username='other')
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        second_session = Client()
        second_session.force_login(self.user)
        session = client.get(reverse('api-v1:auth-csrf'))
        csrf = {'HTTP_X_CSRFTOKEN': session.json()['data']['csrf_token']}
        payload = {'username': other.username, 'password': 'original password', 'confirmation': 'DELETE'}
        self.assertEqual(self.post('account-delete', payload, client).status_code, 403)
        self.assertEqual(self.post('account-delete', payload, client, **csrf).status_code, 400)
        payload['username'] = self.user.username
        self.assertEqual(self.post('account-delete', payload, client, **csrf).status_code, 200)
        self.assertFalse(get_user_model().objects.filter(pk=self.user.pk).exists())
        self.assertTrue(get_user_model().objects.filter(pk=other.pk).exists())
        self.assertEqual(second_session.get(reverse('api-v1:session')).status_code, 401)
