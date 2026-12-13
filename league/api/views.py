import re

from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import ensure_csrf_cookie

from league.models import APP_VERSION_FORMAT, MobileAppUpdate

from .auth import api_methods, api_user_required
from .responses import error, success
from .serializers import session_user


@api_methods('GET')
@api_user_required
def api_index(request):
    return success({'version': 'v1'})


@ensure_csrf_cookie
@api_methods('GET')
@api_user_required(allow_pending=True)
def current_session(request):
    user = request.user
    return success({
        'authenticated': True,
        'user': session_user(user),
    })


def _version_parts(version):
    parts = tuple(int(part) for part in version.split('.'))
    return parts + (0,) * (3 - len(parts))


@never_cache
@api_methods('GET')
def mobile_app_update(request):
    platform = request.GET.get('platform', '')
    version = request.GET.get('version', '')
    if platform not in MobileAppUpdate.Platform.values or not re.fullmatch(APP_VERSION_FORMAT, version):
        return error('invalid_app_version', 'Provide a native platform and app version.', 400)

    update = MobileAppUpdate.objects.filter(platform=platform, enabled=True).first()
    if update and _version_parts(version) < _version_parts(update.target_version):
        return success({'message': update.message})
    return success({'message': None})
