from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings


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
