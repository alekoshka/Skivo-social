"""Профиль пользователя, роли, связь «спортсмен ↔ тренер», цели и уведомления.

Модель пользователя — стандартная auth.User (не заменяется); всё личное — в Profile
(один к одному). Тексты уведомлений в БД не хранятся: только код и параметры, текст
собирается на языке посетителя (правило проекта, CLAUDE.md §7).
"""
from __future__ import annotations

import uuid
from datetime import date
from pathlib import Path

from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext_lazy as _


def conf() -> dict:
    """Настройки модуля (settings.PROFILES) с безопасными значениями по умолчанию."""
    return {
        'MINOR_AGE': 18,                # младше — нужны согласие родителя и ограничения
        'AVATAR_MAX_MB': 5,
        'AVATAR_SIZE_PX': 512,
        'MAX_PENDING_REQUESTS': 10,     # исходящих запросов тренеру/спортсмену одновременно
        **getattr(settings, 'PROFILES', {}),
    }


def avatar_path(instance, filename: str) -> str:
    # случайное имя: по ссылке нельзя угадать чужой аватар; расширение задаёт обработчик
    return f'avatars/{uuid.uuid4().hex}{Path(filename).suffix.lower()}'


class Profile(models.Model):
    class Role(models.TextChoices):
        ATHLETE = 'athlete', _('Athlete')
        COACH = 'coach', _('Coach')

    class Discipline(models.TextChoices):
        SINGLES = 'singles', _('Singles')
        PAIRS = 'pairs', _('Pairs')
        ICE_DANCE = 'ice_dance', _('Ice dance')
        SYNCHRO = 'synchro', _('Synchronized skating')
        RECREATIONAL = 'recreational', _('Recreational skating')

    class Rank(models.TextChoices):
        NONE = 'none', _('No rank')
        YOUTH_3 = 'youth_3', _('3rd youth rank')
        YOUTH_2 = 'youth_2', _('2nd youth rank')
        YOUTH_1 = 'youth_1', _('1st youth rank')
        ADULT_3 = 'adult_3', _('3rd senior rank')
        ADULT_2 = 'adult_2', _('2nd senior rank')
        ADULT_1 = 'adult_1', _('1st senior rank')
        CMS = 'cms', _('Candidate for Master of Sport')
        MS = 'ms', _('Master of Sport')
        MSIC = 'msic', _('Master of Sport, International Class')

    class Rotation(models.TextChoices):
        CCW = 'ccw', _('Counter-clockwise')
        CW = 'cw', _('Clockwise')

    class Theme(models.TextChoices):
        SYSTEM = 'system', _('As on the device')
        LIGHT = 'light', _('Light')
        DARK = 'dark', _('Dark')

    class Visibility(models.TextChoices):
        PRIVATE = 'private', _('Only me and my coaches')
        PUBLIC = 'public', _('All signed-in users')

    class Onboarding(models.TextChoices):
        PENDING = 'pending', _('Not started')
        DONE = 'done', _('Completed')
        DISMISSED = 'dismissed', _('Postponed')

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                                related_name='profile')
    role = models.CharField(_('Role'), max_length=10, choices=Role.choices, default=Role.ATHLETE)
    avatar = models.ImageField(_('Avatar'), upload_to=avatar_path, blank=True)
    bio = models.TextField(_('About me'), max_length=500, blank=True)
    country = models.CharField(_('Country'), max_length=80, blank=True)
    city = models.CharField(_('City'), max_length=80, blank=True)
    birth_date = models.DateField(_('Date of birth'), null=True, blank=True)

    # спорт
    discipline = models.CharField(_('Discipline'), max_length=14, choices=Discipline.choices, blank=True)
    rank = models.CharField(_('Sport rank'), max_length=10, choices=Rank.choices, blank=True)
    skating_since = models.PositiveSmallIntegerField(
        _('Skating since (year)'), null=True, blank=True,
        validators=[MinValueValidator(1950), MaxValueValidator(2100)])
    rotation_direction = models.CharField(_('Rotation direction'), max_length=3,
                                          choices=Rotation.choices, blank=True)
    height_cm = models.PositiveSmallIntegerField(
        _('Height, cm'), null=True, blank=True,
        validators=[MinValueValidator(80), MaxValueValidator(230)])
    weight_kg = models.PositiveSmallIntegerField(
        _('Weight, kg'), null=True, blank=True,
        validators=[MinValueValidator(15), MaxValueValidator(200)])
    learning_jumps = models.JSONField(_('Jumps I am learning'), default=list, blank=True)
    # спортсмен в справочнике анализа: попытки сравниваются внутри одного спортсмена
    athlete = models.OneToOneField('analyzer.Athlete', null=True, blank=True,
                                   on_delete=models.SET_NULL, related_name='profile')

    # настройки
    language = models.CharField(_('Interface language'), max_length=10, blank=True)
    theme = models.CharField(_('Theme'), max_length=6, choices=Theme.choices, default=Theme.SYSTEM)
    notify_coach_inapp = models.BooleanField(_('Coach requests — on the site'), default=True)
    notify_coach_email = models.BooleanField(_('Coach requests — by email'), default=False)
    notify_analysis_inapp = models.BooleanField(_('Finished analyses — on the site'), default=True)
    notify_analysis_email = models.BooleanField(_('Finished analyses — by email'), default=False)
    notify_follow_inapp = models.BooleanField(_('New followers — on the site'), default=True)

    # приватность
    profile_visibility = models.CharField(_('Who can see my profile'), max_length=7,
                                          choices=Visibility.choices, default=Visibility.PRIVATE)
    # те же варианты, что у Video.Visibility (там ещё «мои подписчики»)
    default_video_visibility = models.CharField(_('Who can see my new videos'), max_length=9,
                                                choices=[('public', _('Everyone')),
                                                         ('followers', _('My followers')),
                                                         ('private', _('Only me and my coaches'))],
                                                default=Visibility.PRIVATE)
    messages_from = models.CharField(_('Who can message me'), max_length=9,
                                     choices=[('everyone', _('Everyone who can see my profile')),
                                              ('following', _('Only people I follow')),
                                              ('nobody', _('Nobody'))],
                                     default='everyone')
    ai_use_profile = models.BooleanField(_('Sport profile (discipline, rank, experience, jumps I am learning)'),
                                         default=False)
    ai_use_stats = models.BooleanField(_('Jump statistics and analysis results'), default=False)
    ai_use_goals = models.BooleanField(_('Training goals'), default=False)
    ai_use_coach_notes = models.BooleanField(_('Coach comments on my videos'), default=False)

    # несовершеннолетние: согласие родителя / законного представителя
    guardian_name = models.CharField(_('Parent or guardian name'), max_length=150, blank=True)
    guardian_email = models.EmailField(_('Parent or guardian email'), blank=True)
    guardian_consent_at = models.DateTimeField(_('Guardian consent requested'), null=True, blank=True)
    age_verified_at = models.DateTimeField(_('Age reviewed by administrator'), null=True, blank=True, editable=False)
    guardian_verified_at = models.DateTimeField(_('Guardian consent independently verified'), null=True, blank=True, editable=False)

    onboarding = models.CharField(max_length=10, choices=Onboarding.choices, default=Onboarding.PENDING)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = _('Profile')
        verbose_name_plural = _('Profiles')

    def __str__(self):
        return self.user.get_username()

    # ------------------------------------------------------------------ роли
    @property
    def is_admin(self) -> bool:
        return self.user.is_staff or self.user.is_superuser

    @property
    def is_coach(self) -> bool:
        return self.role == self.Role.COACH

    @property
    def role_label(self) -> str:
        return str(_('Admin')) if self.is_admin else str(self.get_role_display())

    # ------------------------------------------------------------------ возраст
    @property
    def age(self) -> int | None:
        if not self.birth_date:
            return None
        today = date.today()
        b = self.birth_date
        return today.year - b.year - ((today.month, today.day) < (b.month, b.day))

    @property
    def is_minor(self) -> bool:
        a = self.age
        return a is not None and a < conf()['MINOR_AGE']

    @property
    def age_verified(self) -> bool:
        return bool(self.birth_date and self.age_verified_at and self.age is not None and self.age >= 0)

    @property
    def has_guardian_consent(self) -> bool:
        return bool(self.guardian_consent_at and self.guardian_verified_at
                    and self.guardian_verified_at >= self.guardian_consent_at)

    @property
    def restricted(self) -> bool:
        return not self.age_verified or (self.is_minor and not self.has_guardian_consent)

    @property
    def privacy_limited(self) -> bool:
        return not self.age_verified or self.is_minor

    @property
    def effective_profile_visibility(self) -> str:
        return self.Visibility.PRIVATE if self.privacy_limited else self.profile_visibility

    @property
    def effective_video_visibility(self) -> str:
        return self.Visibility.PRIVATE if self.privacy_limited else self.default_video_visibility

    @property
    def display_name(self) -> str:
        return self.user.get_full_name() or self.user.get_username()

    @property
    def initials(self) -> str:
        parts = [p for p in (self.user.first_name, self.user.last_name) if p]
        if not parts:
            parts = [self.user.get_username()]
        return ''.join(p[0] for p in parts[:2]).upper()

    @property
    def experience_years(self) -> int | None:
        if not self.skating_since:
            return None
        return max(0, date.today().year - self.skating_since)

    def completeness(self) -> int:
        """Доля заполненных полей профиля, % (для подсказки «заполните профиль»)."""
        u = self.user
        filled = [bool(u.first_name), bool(u.last_name), bool(self.avatar), bool(self.bio),
                  bool(self.country), bool(self.city), bool(self.birth_date),
                  bool(self.discipline), bool(self.rank), bool(self.skating_since),
                  bool(self.rotation_direction), bool(self.learning_jumps)]
        return round(100 * sum(filled) / len(filled))

    def get_athlete(self):
        """Запись в справочнике спортсменов для сравнения попыток (создаётся при первой загрузке)."""
        from analyzer.models import Athlete
        if self.athlete_id:
            return self.athlete
        name = f'@{self.user.get_username()}'
        athlete = Athlete.objects.filter(name__iexact=name).first()
        if athlete is None or hasattr(athlete, 'profile'):
            athlete = Athlete.objects.create(name=name if athlete is None else f'{name}-{self.user.pk}')
        self.athlete = athlete
        self.save(update_fields=['athlete'])
        return athlete


class CoachLink(models.Model):
    """Запрос / связь «спортсмен ↔ тренер». Доступ тренера — только к разрешённым разделам."""

    class Status(models.TextChoices):
        PENDING = 'pending', _('Waiting for an answer')
        ACCEPTED = 'accepted', _('Active')
        DECLINED = 'declined', _('Declined')
        CANCELLED = 'cancelled', _('Cancelled')
        ENDED = 'ended', _('Ended')

    ACTIVE = (Status.PENDING, Status.ACCEPTED)

    athlete = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                                related_name='coach_links')
    coach = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                              related_name='athlete_links')
    initiated_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                                     related_name='+')
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    message = models.CharField(_('Message'), max_length=300, blank=True)

    # что спортсмен разрешил тренеру (по умолчанию — ничего лишнего)
    share_profile = models.BooleanField(_('Sport profile'), default=True)
    share_stats = models.BooleanField(_('Statistics and jump history'), default=False)
    share_videos = models.BooleanField(_('Private videos and their analysis'), default=False)
    share_goals = models.BooleanField(_('Training goals'), default=False)
    share_physical = models.BooleanField(_('Age, height and weight'), default=False)

    created_at = models.DateTimeField(auto_now_add=True)
    responded_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']
        verbose_name = _('Coach link')
        verbose_name_plural = _('Coach links')
        constraints = [
            models.UniqueConstraint(fields=['athlete', 'coach'],
                                    condition=Q(status__in=['pending', 'accepted']),
                                    name='one_open_link_per_pair'),
            models.CheckConstraint(condition=~Q(athlete=models.F('coach')), name='no_self_link'),
        ]

    def __str__(self):
        return f'{self.athlete} → {self.coach} ({self.status})'

    @property
    def is_pending(self):
        return self.status == self.Status.PENDING

    @property
    def is_active(self):
        return self.status == self.Status.ACCEPTED

    def other(self, user):
        return self.coach if user.pk == self.athlete_id else self.athlete

    def close(self, status):
        self.status = status
        self.responded_at = timezone.now()
        self.save(update_fields=['status', 'responded_at'])


class TrainingGoal(models.Model):
    """Тренировочная цель. Прогресс считается по реальным попыткам (stats.goal_progress)."""

    class Status(models.TextChoices):
        ACTIVE = 'active', _('In progress')
        ACHIEVED = 'achieved', _('Achieved')
        ARCHIVED = 'archived', _('Archived')

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='goals')
    title = models.CharField(_('Goal'), max_length=200)
    jump = models.CharField(_('Jump'), max_length=4, blank=True)
    target_clean = models.PositiveSmallIntegerField(
        _('Clean attempts needed'), null=True, blank=True,
        validators=[MinValueValidator(1), MaxValueValidator(500)])
    deadline = models.DateField(_('Deadline'), null=True, blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.ACTIVE)
    created_at = models.DateTimeField(auto_now_add=True)
    achieved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['status', 'deadline', '-created_at']
        verbose_name = _('Training goal')
        verbose_name_plural = _('Training goals')

    def __str__(self):
        return self.title


class Notification(models.Model):
    """Уведомление на сайте. Текст собирается при показе из kind + params."""

    class Kind(models.TextChoices):
        COACH_REQUEST = 'coach_request', _('New coach request')
        COACH_ACCEPTED = 'coach_accepted', _('Request accepted')
        COACH_DECLINED = 'coach_declined', _('Request declined')
        COACH_ENDED = 'coach_ended', _('Link ended')
        ANALYSIS_DONE = 'analysis_done', _('Analysis finished')
        ANALYSIS_FAILED = 'analysis_failed', _('Analysis failed')
        FOLLOW = 'follow', _('New follower')
        ASSISTANT_REPLY = 'assistant_reply', _('Tony answered')

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                             related_name='notifications')
    kind = models.CharField(max_length=20, choices=Kind.choices)
    params = models.JSONField(default=dict, blank=True)
    url = models.CharField(max_length=200, blank=True)
    read_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        verbose_name = _('Notification')
        verbose_name_plural = _('Notifications')

    def __str__(self):
        return f'{self.user}: {self.kind}'


class Follow(models.Model):
    """Подписка: follower подписан на following. Любые роли (спортсмен/тренер), без одобрения;
    доступа к закрытым данным подписка не даёт — только связь и уведомление."""
    follower = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='following_set')
    following = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='follower_set')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        verbose_name = _('Follow')
        verbose_name_plural = _('Follows')
        constraints = [
            models.UniqueConstraint(fields=['follower', 'following'], name='unique_follow'),
            models.CheckConstraint(condition=~Q(follower=models.F('following')), name='no_self_follow'),
        ]

    def __str__(self):
        return f'{self.follower} → {self.following}'


class Conversation(models.Model):
    """Личная переписка двух пользователей; user1.pk < user2.pk — одна беседа на пару."""
    user1 = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='+')
    user2 = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ['-updated_at']
        verbose_name = _('Conversation')
        verbose_name_plural = _('Conversations')
        constraints = [
            models.UniqueConstraint(fields=['user1', 'user2'], name='unique_conversation'),
            models.CheckConstraint(condition=Q(user1__lt=models.F('user2')), name='conversation_ordered_pair'),
        ]

    def __str__(self):
        return f'{self.user1} ↔ {self.user2}'

    @classmethod
    def between(cls, a, b, create=False):
        u1, u2 = (a, b) if a.pk < b.pk else (b, a)
        if create:
            return cls.objects.get_or_create(user1=u1, user2=u2)[0]
        return cls.objects.filter(user1=u1, user2=u2).first()

    @classmethod
    def for_user(cls, user):
        return cls.objects.filter(Q(user1=user) | Q(user2=user))

    def other(self, user):
        return self.user2 if self.user1_id == user.pk else self.user1


class Message(models.Model):
    conversation = models.ForeignKey(Conversation, on_delete=models.CASCADE, related_name='messages')
    sender = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='+')
    text = models.TextField(_('Message'), max_length=2000)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    read_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['created_at', 'pk']
        verbose_name = _('Message')
        verbose_name_plural = _('Messages')

    def __str__(self):
        return f'{self.sender}: {self.text[:40]}'


class HiddenViewer(models.Model):
    """«Скрыть мои видео от…»: viewer не видит видео owner (публичные и для подписчиков).
    Ему об этом не сообщается; доступ тренеров настраивается отдельно (CoachLink.share_videos)."""
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='hidden_viewers')
    viewer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        verbose_name = _('Hidden viewer')
        verbose_name_plural = _('Hidden viewers')
        constraints = [
            models.UniqueConstraint(fields=['owner', 'viewer'], name='unique_hidden_viewer'),
            models.CheckConstraint(condition=~Q(owner=models.F('viewer')), name='no_self_hide'),
        ]

    def __str__(self):
        return f'{self.owner} ⊘ {self.viewer}'
