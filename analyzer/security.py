"""Shared account checks and modest fixed-window limits for the pilot deployment."""
import time

from django.conf import settings
from django.core.cache import cache
from django.utils.translation import gettext as _


def account_ready(user):
    """A self-declared birth date or checkbox alone is not sufficient."""
    if not user.is_authenticated:
        return False
    from profiles.notify import get_profile
    if get_profile(user).restricted:
        return False
    if settings.ACCOUNT_EMAIL_VERIFICATION == 'mandatory':
        from allauth.account.models import EmailAddress
        return EmailAddress.objects.filter(user=user, verified=True).exists()
    return True


def access_message():
    return _('Verify your email, complete your date of birth, and wait for administrator age/guardian review before using this feature.')


def take_quota(user, operation, seconds, per_user, global_limit):
    """Atomic cache increments. LocMem suits the current one-worker deployment only;
    use a shared cache when adding workers. Limits reset on process restart."""
    bucket = int(time.time()) // seconds

    def count(scope, limit):
        key = f'skivo:quota:{operation}:{scope}:{bucket}'
        cache.add(key, 0, timeout=seconds + 1)
        try:
            return cache.incr(key) <= limit
        except ValueError:
            # An evicted/missing counter is recreated; fail closed on a second miss.
            cache.add(key, 0, timeout=seconds + 1)
            try:
                return cache.incr(key) <= limit
            except ValueError:
                return False

    return count(f'user-{user.pk}', per_user) and count('global', global_limit)

def ai_policy(user):
    """Fingerprint current authorization and optional profile-sharing settings."""
    from profiles.models import Profile
    p = Profile.objects.get(user=user)
    return [user.pk, str(p.age_verified_at), str(p.guardian_verified_at),
            p.ai_use_profile, p.ai_use_stats, p.ai_use_goals, p.ai_use_coach_notes]
