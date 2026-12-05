from django.contrib.auth.models import User
from django.db import transaction
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone

from ..models import PushSubscription, Season, SeasonWelcome, UserProfile
from ..push import send_push
from .native_push import send_native_push


class UnknownMembershipAction(Exception):
    pass


class SelfAccessChangeNotAllowed(Exception):
    pass


def current_season(now=None):
    now = now or timezone.now()
    return Season.objects.filter(
        active=True, starts_at__lte=now, ends_at__gte=now,
    ).order_by('-starts_at').first()


def acknowledge_season(user, season):
    return SeasonWelcome.objects.get_or_create(user=user, season=season)


def acknowledge_current_season(user, now=None):
    season = current_season(now=now)
    if not season:
        return None, False
    welcome, created = acknowledge_season(user, season)
    return welcome, created


def mark_voting_guide_seen(user):
    profile, _ = UserProfile.objects.get_or_create(user=user)
    if not profile.voting_guide_seen:
        profile.voting_guide_seen = True
        profile.save(update_fields=['voting_guide_seen'])
    return profile


def accept_submission_rules(user, now=None):
    profile, _ = UserProfile.objects.get_or_create(user=user)
    profile.submission_rules_accepted_at = now or timezone.now()
    profile.save(update_fields=['submission_rules_accepted_at'])
    return profile


def _notify_after_commit(users, event_key, title, body, destination, *, event_at):
    subscriptions = PushSubscription.objects.filter(user__in=users)
    transaction.on_commit(
        lambda: send_push(subscriptions, event_key, title, body, destination),
        robust=True,
    )
    transaction.on_commit(
        lambda: send_native_push(users, event_key, title, body, destination, event_at=event_at),
        robust=True,
    )


@transaction.atomic
def create_member(form):
    """Save a validated signup and alert staff if approval is required."""
    user = form.save()
    profile, _ = UserProfile.objects.get_or_create(user=user)
    now = timezone.now()
    profile.approved = bool(user.is_staff or user.is_superuser)
    profile.approved_at = now if profile.approved else None
    profile.save(update_fields=['approved', 'approved_at'])
    if not profile.approved:
        admins = User.objects.filter(Q(is_staff=True) | Q(is_superuser=True), is_active=True)
        name = user.first_name or user.username
        _notify_after_commit(
            admins, f'user:{user.pk}:approval-requested', 'New account needs approval',
            f'{name} is waiting for approval.', reverse('control_users'), event_at=now,
        )
    return user


@transaction.atomic
def apply_membership_action(target, action, actor, now=None):
    """Apply one existing staff membership command to a user."""
    target = User.objects.select_for_update().get(pk=target.pk)
    removing_own_access = target == actor and (
        (action == 'toggle_active' and target.is_active)
        or (action == 'toggle_staff' and target.is_staff)
    )
    if removing_own_access:
        raise SelfAccessChangeNotAllowed

    already_has_staff_access = target.is_staff or target.is_superuser
    if action == 'toggle_staff':
        target.is_staff = not target.is_staff
        target.save(update_fields=['is_staff'])
    elif action == 'toggle_active':
        target.is_active = not target.is_active
        target.save(update_fields=['is_active'])
    elif action != 'approve':
        raise UnknownMembershipAction

    profile, _ = UserProfile.objects.get_or_create(user=target)
    granting_approval = action == 'approve' or (action == 'toggle_staff' and target.is_staff)
    if granting_approval and not profile.approved:
        profile.approved = True
        profile.approved_at = now or timezone.now()
        profile.save(update_fields=['approved', 'approved_at'])
        if not already_has_staff_access:
            _notify_after_commit(
                [target], f'user:{target.pk}:approved', 'You’re approved!',
                'Your QueueUp account is ready. Tap to enter the league.', reverse('home'),
                event_at=profile.approved_at,
            )
    return target
