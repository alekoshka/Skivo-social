"""Профиль создаётся вместе с пользователем; роль тренера синхронизируется с группой «coach»
(её уже использует подпись «Заметка тренера» в analyzer)."""
from django.conf import settings
from django.contrib.auth.models import Group
from allauth.account.signals import user_logged_in   # сигнал allauth передаёт и ответ
from django.db.models.signals import post_save, pre_delete, pre_save
from django.dispatch import receiver

from .models import Profile

COACH_GROUP = 'coach'


@receiver(pre_save, sender=Profile)
def invalidate_changed_verification(sender, instance, raw=False, update_fields=None, **kwargs):
    if raw or not instance.pk:
        return
    previous = Profile.objects.filter(pk=instance.pk).values(
        'birth_date', 'guardian_name', 'guardian_email').first()
    if not previous:
        return
    # A partial update without these fields does not change identity data.
    changed = lambda name: (update_fields is None or name in update_fields) and previous[name] != getattr(instance, name)
    if changed('birth_date'):
        instance.age_verified_at = None
        instance.guardian_verified_at = None
        Profile.objects.filter(pk=instance.pk).update(age_verified_at=None, guardian_verified_at=None)
    elif changed('guardian_name') or changed('guardian_email'):
        instance.guardian_verified_at = None
        Profile.objects.filter(pk=instance.pk).update(guardian_verified_at=None)


@receiver(post_save, sender=settings.AUTH_USER_MODEL)
def create_profile(sender, instance, created, raw=False, **kwargs):
    if raw:
        return
    if created:
        Profile.objects.get_or_create(user=instance)


@receiver(post_save, sender=Profile)
def sync_coach_group(sender, instance, raw=False, **kwargs):
    if raw:
        return
    group, _ = Group.objects.get_or_create(name=COACH_GROUP)
    if instance.is_coach:
        instance.user.groups.add(group)
    else:
        instance.user.groups.remove(group)


@receiver(pre_delete, sender=settings.AUTH_USER_MODEL)
def cleanup_user_files(sender, instance, **kwargs):
    """Удаление пользователя (сам или через админку): его видео удаляются вместе с файлами
    (Video.delete), аватар — с диска. Остальное удалит CASCADE."""
    from analyzer.models import Video
    for video in Video.objects.filter(owner=instance):
        video.delete()
    profile = Profile.objects.filter(user=instance).first()
    if profile and profile.avatar:
        profile.avatar.delete(save=False)


@receiver(user_logged_in)
def apply_profile_language(sender, request, user, response=None, **kwargs):
    """Язык из профиля после входа (allauth передаёт ответ — ставим cookie языка)."""
    profile = Profile.objects.filter(user=user).only('language').first()
    if response is not None and profile and profile.language:
        response.set_cookie(settings.LANGUAGE_COOKIE_NAME, profile.language,
                            max_age=365 * 24 * 3600, samesite='Lax')
