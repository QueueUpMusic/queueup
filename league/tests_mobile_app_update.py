from django.test import TestCase
from django.urls import reverse

from league.models import MobileAppUpdate


class MobileAppUpdateTests(TestCase):
    def setUp(self):
        self.url = reverse('api-v1:mobile-app-update')

    def check_update(self, platform, version, message):
        response = self.client.get(self.url, {'platform': platform, 'version': version})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {'ok': True, 'data': {'message': message}})
        self.assertIn('no-store', response['Cache-Control'])

    def test_anonymous_update_check_uses_numeric_version_and_platform(self):
        MobileAppUpdate.objects.create(platform='ios', enabled=True, target_version='1.10', message='Update for new features.')
        MobileAppUpdate.objects.create(platform='android', enabled=True, target_version='1.4.0')

        self.check_update('ios', '1.9.1', 'Update for new features.')
        self.check_update('ios', '1.10.0', None)
        self.check_update('ios', '2.0.0', None)
        self.check_update('android', '1.3.0', '')
        self.check_update('android', '1.4', None)

    def test_absent_and_disabled_platforms_do_not_prompt(self):
        MobileAppUpdate.objects.create(platform='ios', target_version='1.4.0', message='Coming soon.')

        self.check_update('ios', '1.3.0', None)
        self.check_update('android', '1.3.0', None)

    def test_rejects_web_and_invalid_versions(self):
        for platform, version in [('web', '1.3.0'), ('ios', 'latest'), ('ios', '1.3.0\n'), ('android', '')]:
            with self.subTest(platform=platform, version=version):
                response = self.client.get(self.url, {'platform': platform, 'version': version})
                self.assertEqual(response.status_code, 400)
