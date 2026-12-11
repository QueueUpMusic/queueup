import json

from django.conf import settings
from django.contrib.auth import get_user_model, login, logout
from django.contrib.auth.forms import PasswordResetForm, SetPasswordForm
from django.contrib.auth.tokens import default_token_generator
from django.db import transaction
from django.middleware.csrf import get_token
from django.utils.encoding import force_str
from django.utils.http import urlsafe_base64_decode

from ..forms import AccountDeletionForm, QueueUpAuthenticationForm, SignupForm
from ..services.account_deletion import delete_account, validate_deletion_attempt
from ..services import membership as membership_service
from .auth import api_methods, api_user_required
from .responses import error, success
from .serializers import session_user


def _json_body(request):
    try:
        value = json.loads(request.body or '{}')
    except (TypeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _session_response(user):
    return {
        'authenticated': True,
        'user': session_user(user),
    }


def _form_error_response(form):
    return error(
        'validation_failed',
        'Form validation failed.',
        400,
        errors=form.errors.get_json_data(),
    )


@api_methods('GET')
def csrf_token(request):
    return success({'csrf_token': get_token(request)})


@api_methods('POST')
def login_user(request):
    body = _json_body(request)
    if body is None:
        return error('invalid_json', 'A JSON object is required.', 400)

    form = QueueUpAuthenticationForm(request=request, data={
        'username': body.get('identifier', body.get('username', '')),
        'password': body.get('password', ''),
    })
    if not form.is_valid():
        return _form_error_response(form)

    user = form.get_user()
    login(request, user)
    return success(_session_response(user))


@api_methods('POST')
def signup(request):
    body = _json_body(request)
    if body is None:
        return error('invalid_json', 'A JSON object is required.', 400)

    form_data = {
        'display_name': body.get('display_name', ''),
        'username': body.get('username', ''),
        'email': body.get('email', ''),
        'password1': body.get('password', ''),
        'password2': body.get('password_confirm', ''),
        # Identity comparison keeps terms opt-in: JSON 1, "true", etc. do
        # not satisfy the mobile contract's explicit boolean requirement.
        'agree_to_terms': body.get('agree_to_terms') is True,
    }
    form = SignupForm(form_data)
    if not form.is_valid():
        return _form_error_response(form)

    user = membership_service.create_member(form)
    login(request, user)
    return success(_session_response(user))


@api_methods('POST')
@api_user_required(allow_pending=True)
def logout_user(request):
    logout(request)
    return success({'authenticated': False, 'user': None})


@api_methods('POST')
def request_password_reset(request):
    body = _json_body(request)
    if body is None or not isinstance(body.get('email'), str):
        return error('invalid_email', 'Enter a valid email address.', 400)

    form = PasswordResetForm({'email': body['email']})
    if not form.is_valid():
        return _form_error_response(form)

    form.save(
        request=request,
        use_https=request.is_secure(),
        subject_template_name='league/password_reset_subject.txt',
        email_template_name='league/password_reset_email.txt',
        html_email_template_name='league/password_reset_email.html',
        extra_email_context={'expo_web_origin': settings.EXPO_WEB_ORIGIN},
    )
    return success()


@api_methods('POST')
@transaction.atomic
def confirm_password_reset(request):
    body = _json_body(request)
    if body is None or not all(
        isinstance(body.get(key), str) for key in ('uid', 'token', 'password', 'password_confirm')
    ):
        return error('invalid_json', 'Reset link and both password fields are required.', 400)

    users = get_user_model()
    try:
        uid = force_str(urlsafe_base64_decode(body['uid']))
        user = users.objects.select_for_update().filter(pk=uid, is_active=True).first()
    except (ValueError, OverflowError, UnicodeError):
        user = None
    if user is None or not default_token_generator.check_token(user, body['token']):
        return error('invalid_reset_link', 'This reset link is invalid or has expired. Request a new link.', 400)

    form = SetPasswordForm(user, {'new_password1': body['password'], 'new_password2': body['password_confirm']})
    if not form.is_valid():
        return _form_error_response(form)
    form.save()
    return success()


@api_methods('POST')
@api_user_required(allow_pending=True)
def delete_current_account(request):
    body = _json_body(request)
    if body is None or not all(isinstance(body.get(key), str) for key in ('username', 'password', 'confirmation')):
        return error('invalid_json', 'Username, password, and confirmation are required.', 400)

    # Serialize password rechecks and deletion with a concurrent password reset.
    User = get_user_model()
    with transaction.atomic():
        user = User.objects.select_for_update().filter(pk=request.user.pk, is_active=True).first()
        if user is None:
            return error('authentication_required', 'Authentication is required.', 401)
        form = AccountDeletionForm(body, user=user)
        if not validate_deletion_attempt(form, user):
            return _form_error_response(form)
        delete_account(user)
    logout(request)
    return success()
