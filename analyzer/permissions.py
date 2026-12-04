"""Права доступа к видео и разметке. Проверяются на сервере в каждой вьюхе.

Видео без владельца (гостевые и старые загрузки) работают как раньше: их видят и
размечают все (EDIT_REQUIRES_LOGIN = False). Видео с владельцем (загружено вошедшим
пользователем):
- смотреть: владелец, персонал; все — если видимость «public»; подписчики владельца — если
  «followers»; тренеры владельца — если спортсмен разрешил тренеру «личные видео»
  (profiles.CoachLink.share_videos). Кого владелец добавил в «Скрыть мои видео от…»
  (profiles.HiddenViewer), тот не видит его публичные видео и видео для подписчиков (вошедший);
  разрешение тренеру — отдельное и этим списком не отменяется;
- размечать (заметки, отметки, отрыв): владелец, персонал, такие тренеры;
- редактировать описание, переобрабатывать, удалять: только владелец и персонал.
Чужое приватное видео отвечает 404, а не 403 — не раскрываем, что оно существует.
"""
from django.conf import settings
from django.db.models import Q


def _is_staff(user) -> bool:
    return bool(user and user.is_authenticated and (user.is_staff or user.is_superuser))


def coached_athlete_ids(user, scope: str = 'share_videos') -> set[int]:
    """Спортсмены, которые дали этому тренеру доступ к разделу `scope`."""
    if not (user and user.is_authenticated):
        return set()
    from profiles.models import CoachLink
    return set(CoachLink.objects.filter(coach=user, status=CoachLink.Status.ACCEPTED,
                                        **{scope: True}).values_list('athlete_id', flat=True))


def followed_ids(user) -> set[int]:
    if not (user and user.is_authenticated):
        return set()
    from profiles.models import Follow
    return set(Follow.objects.filter(follower=user).values_list('following_id', flat=True))


def hidden_from_ids(user) -> set[int]:
    """Владельцы, скрывшие свои видео от этого пользователя."""
    if not (user and user.is_authenticated):
        return set()
    from profiles.models import HiddenViewer
    return set(HiddenViewer.objects.filter(viewer=user).values_list('owner_id', flat=True))


def visible_videos(user, qs=None):
    """Видео, которые пользователь может видеть (для списков, ленты, истории, сравнения)."""
    from .models import Video
    qs = Video.objects.all() if qs is None else qs
    if _is_staff(user):
        return qs
    if not (user and user.is_authenticated):
        return qs.filter(Q(owner__isnull=True) | Q(visibility=Video.Visibility.PUBLIC))
    hidden = hidden_from_ids(user)
    social = Q(visibility=Video.Visibility.PUBLIC) | Q(visibility=Video.Visibility.FOLLOWERS,
                                                      owner_id__in=followed_ids(user))
    q = (Q(owner__isnull=True) | Q(owner=user) | Q(owner_id__in=coached_athlete_ids(user))
         | (social & ~Q(owner_id__in=hidden)))
    return qs.filter(q)


def can_view_video(user, video) -> bool:
    if video.owner_id is None or _is_staff(user):
        return True
    authed = bool(user and user.is_authenticated)
    if authed and (user.pk == video.owner_id or video.owner_id in coached_athlete_ids(user)):
        return True
    if video.visibility == 'public':
        return not (authed and video.owner_id in hidden_from_ids(user))
    if video.visibility == 'followers' and authed:
        return video.owner_id in followed_ids(user) and video.owner_id not in hidden_from_ids(user)
    return False


def can_manage_video(user, video) -> bool:
    """Описание, переобработка, удаление."""
    if video.owner_id is None:
        return True
    return bool(user and user.is_authenticated and (user.pk == video.owner_id or _is_staff(user)))


def can_edit(request, note=None, video=None) -> bool:
    """Разметка: отметки, заметки, отметка отрыва."""
    user = request.user
    if video is not None and video.owner_id is not None:
        if not (user.is_authenticated and (user.pk == video.owner_id or _is_staff(user)
                                           or video.owner_id in coached_athlete_ids(user))):
            return False
        if note is not None and note.author_id and note.author_id != user.pk \
                and user.pk != video.owner_id and not _is_staff(user):
            return False
        return True
    if not settings.ANALYZER.get('EDIT_REQUIRES_LOGIN', False):
        return True
    if not user.is_authenticated:
        return False
    if note is not None and note.author_id == user.pk:
        return True
    return user.is_staff or user.has_perm('analyzer.change_video')
