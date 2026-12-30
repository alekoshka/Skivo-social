"""Server-side authorization: unknown/legacy media are private by default."""
from datetime import date

from django.db.models import F, Q
from django.utils import timezone


def _is_staff(user) -> bool:
    return bool(user and user.is_authenticated and (user.is_staff or user.is_superuser))


def _adult_cutoff():
    from profiles.models import conf
    today = timezone.localdate()
    years = conf()['MINOR_AGE']
    try:
        return today.replace(year=today.year - years)
    except ValueError:  # 29 February
        return today.replace(year=today.year - years, day=28)


def adult_profile_q(prefix=''):
    """Only independently age-reviewed adults may publish social content."""
    return Q(**{prefix + 'age_verified_at__isnull': False,
                prefix + 'birth_date__lte': _adult_cutoff()})


def eligible_profile_q(prefix=''):
    return adult_profile_q(prefix) | Q(**{
        prefix + 'age_verified_at__isnull': False,
        prefix + 'birth_date__gt': _adult_cutoff(),
        prefix + 'guardian_consent_at__isnull': False,
        prefix + 'guardian_verified_at__gte': F(prefix + 'guardian_consent_at'),
    })


def profile_eligible(user) -> bool:
    if not (user and user.is_authenticated):
        return False
    from profiles.notify import get_profile
    return not get_profile(user).restricted


def coached_athlete_ids(user, scope: str = 'share_videos') -> set[int]:
    """Only current, consented coach links confer access."""
    if not profile_eligible(user):
        return set()
    from profiles.models import CoachLink
    return set(CoachLink.objects.filter(
        eligible_profile_q('athlete__profile__'), coach=user,
        status=CoachLink.Status.ACCEPTED, **{scope: True}
    ).values_list('athlete_id', flat=True))


def followed_ids(user) -> set[int]:
    if not (user and user.is_authenticated):
        return set()
    from profiles.models import Follow
    return set(Follow.objects.filter(follower=user).values_list('following_id', flat=True))


def hidden_from_ids(user) -> set[int]:
    if not (user and user.is_authenticated):
        return set()
    from profiles.models import HiddenViewer
    return set(HiddenViewer.objects.filter(viewer=user).values_list('owner_id', flat=True))


def visible_videos(user, qs=None):
    from .models import Video
    qs = Video.objects.all() if qs is None else qs
    if _is_staff(user):
        return qs
    social = Q(visibility=Video.Visibility.PUBLIC)
    if not (user and user.is_authenticated):
        return qs.filter(adult_profile_q('owner__profile__'), social)
    hidden = hidden_from_ids(user)
    social |= Q(visibility=Video.Visibility.FOLLOWERS, owner_id__in=followed_ids(user))
    social &= adult_profile_q('owner__profile__') & ~Q(owner_id__in=hidden)
    return qs.filter(Q(owner=user) | Q(owner_id__in=coached_athlete_ids(user)) | social)


def can_view_video(user, video) -> bool:
    if _is_staff(user):
        return True
    if video.owner_id is None:
        return False
    authed = bool(user and user.is_authenticated)
    if authed and (user.pk == video.owner_id or video.owner_id in coached_athlete_ids(user)):
        return True
    from profiles.notify import get_profile
    if get_profile(video.owner).privacy_limited:
        return False
    if video.visibility == 'public':
        return not (authed and video.owner_id in hidden_from_ids(user))
    if video.visibility == 'followers' and authed:
        return video.owner_id in followed_ids(user) and video.owner_id not in hidden_from_ids(user)
    return False


def can_manage_video(user, video) -> bool:
    return bool(_is_staff(user) or (user and user.is_authenticated and video.owner_id == user.pk))


def can_edit(request, note=None, video=None) -> bool:
    if _is_staff(request.user):
        return True
    user = request.user
    if video is None or video.owner_id is None or not profile_eligible(user):
        return False
    if user.pk != video.owner_id and video.owner_id not in coached_athlete_ids(user):
        return False
    if note is not None and note.author_id and note.author_id != user.pk and user.pk != video.owner_id:
        return False
    return True
