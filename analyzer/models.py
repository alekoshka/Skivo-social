from pathlib import Path

from django.core.validators import FileExtensionValidator, MaxValueValidator, MinValueValidator
from django.db import models
from django.utils.translation import gettext_lazy as _

from .services.scoring import JUMP_CHOICES

VIDEO_EXTENSIONS = ['mp4', 'mov', 'm4v', 'avi', 'mkv', 'webm']


class Athlete(models.Model):
    """Спортсмен. Сравнение попыток идёт только внутри одного спортсмена (методика)."""
    name = models.CharField(_('Name'), max_length=200, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['name']
        verbose_name = _('Skater')
        verbose_name_plural = _('Skaters')

    def __str__(self):
        return self.name

    @classmethod
    def by_name(cls, name: str):
        """Найти спортсмена без учёта регистра или создать. Пустое имя → None."""
        name = ' '.join((name or '').split())
        if not name:
            return None
        found = cls.objects.filter(name__iexact=name).first()
        return found or cls.objects.create(name=name)


class Video(models.Model):
    """Загруженное видео и состояние его обработки."""

    class Status(models.TextChoices):
        UPLOADED = 'uploaded', _('Uploaded')
        SLOWING = 'slowing', _('Slowing down (RIFE, GPU)')
        POSE = 'pose', _('Detecting pose (model 1)')
        ANALYZING = 'analyzing', _('Analysing the jump (model 2)')
        RENDERING = 'rendering', _('Drawing the skeleton')
        DONE = 'done', _('Done')
        FAILED = 'failed', _('Processing error')

    class Interpolation(models.TextChoices):
        RIFE = 'rife', _('RIFE neural network on GPU (smoothest)')
        MCI = 'mci', _('CPU: motion interpolation (slow)')
        BLEND = 'blend', _('CPU: frame blending')
        DUPLICATE = 'duplicate', _('CPU: frame duplication (fast)')

    class Rotation(models.TextChoices):
        AUTO = 'auto', _('Detect automatically')
        CCW = 'ccw', _('Counter-clockwise (lands on the right foot)')
        CW = 'cw', _('Clockwise (lands on the left foot)')

    class Visibility(models.TextChoices):
        PUBLIC = 'public', _('Everyone')
        FOLLOWERS = 'followers', _('My followers')
        PRIVATE = 'private', _('Only me and my coaches')

    IN_PROGRESS = {Status.UPLOADED, Status.SLOWING, Status.POSE, Status.ANALYZING, Status.RENDERING}

    title = models.CharField(_('Title'), max_length=200)
    # Владелец — вошедший пользователь, загрузивший видео. Видео без владельца (гости,
    # старые загрузки) доступны всем, как и раньше (permissions.can_view_video).
    owner = models.ForeignKey('auth.User', verbose_name=_('Owner'), null=True, blank=True,
                              on_delete=models.CASCADE, related_name='videos')
    visibility = models.CharField(_('Who can see this video'), max_length=9,
                                  choices=Visibility.choices, default=Visibility.PRIVATE)
    athlete = models.ForeignKey(Athlete, verbose_name=_('Skater'), on_delete=models.SET_NULL,
                                null=True, blank=True, related_name='videos')
    declared_jump = models.CharField(
        _('Declared jump (optional)'), max_length=4, choices=JUMP_CHOICES, blank=True,
        help_text=_('Leave empty to let the model recognise the jump from the entry and '
                    'take-off. If filled in, the declared and recognised jumps are compared.'),
    )
    rotation_direction = models.CharField(
        _('Rotation direction'), max_length=4, choices=Rotation.choices, default=Rotation.AUTO,
    )
    notes = models.TextField(_('Notes'), blank=True)

    original = models.FileField(
        _('Original video'), upload_to='videos/original/',
        validators=[FileExtensionValidator(VIDEO_EXTENSIONS)],
    )
    slowmo_factor = models.FloatField(
        _('Slow-down factor'), default=4.0,
        validators=[MinValueValidator(2.0), MaxValueValidator(16.0)],
    )
    interpolation = models.CharField(
        _('Slow-motion method'), max_length=10, choices=Interpolation.choices,
        default=Interpolation.RIFE,
    )
    slowmo_engine = models.CharField(_('Engine actually used'), max_length=10, blank=True)
    # Ручная отметка отрыва (секунды исходного видео) — если анализ её не нашёл или ошибся
    takeoff_manual_s = models.FloatField(_('Take-off (manual), s'), null=True, blank=True)

    # Результаты обработки
    slowed = models.FileField(_('Slow-motion video'), upload_to='videos/slowed/', blank=True)
    skeleton = models.FileField(_('Slow motion + skeleton'), upload_to='videos/skeleton/', blank=True)
    thumbnail = models.ImageField(_('Thumbnail'), upload_to='videos/thumbs/', blank=True)
    pose_data = models.FileField(_('Keypoints (npz)'), upload_to='poses/', blank=True)

    # Метаданные исходника
    fps = models.FloatField(null=True, blank=True)
    frame_count = models.IntegerField(null=True, blank=True)
    width = models.IntegerField(null=True, blank=True)
    height = models.IntegerField(null=True, blank=True)
    duration = models.FloatField(_('Duration, s'), null=True, blank=True)

    status = models.CharField(_('Status'), max_length=12, choices=Status.choices,
                              default=Status.UPLOADED)
    progress = models.PositiveSmallIntegerField(_('Progress, %'), default=0)
    error_message = models.TextField(blank=True)

    created_at = models.DateTimeField(_('Uploaded'), auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']
        verbose_name = _('Video')
        verbose_name_plural = _('Videos')

    def __str__(self):
        return f'{self.title} ({self.declared_jump or "auto"})'

    @property
    def is_processing(self) -> bool:
        return self.status in self.IN_PROGRESS

    @property
    def takeoff_s(self) -> float | None:
        """Отрыв (первый кадр, где оба конька в воздухе), секунды исходного видео:
        ручная отметка важнее автоматической."""
        if self.takeoff_manual_s is not None:
            return self.takeoff_manual_s
        report = JumpReport.objects.filter(video=self).only('takeoff_time').first()
        return report.takeoff_time if report else None

    @property
    def video_for_player(self):
        """Какой файл показывать в плеере и во сколько раз он замедлен."""
        if self.skeleton:
            return self.skeleton, self.slowmo_factor
        if self.slowed:
            return self.slowed, self.slowmo_factor
        return self.original, 1.0

    @property
    def original_playable(self) -> bool:
        """Браузер гарантированно играет только mp4/webm (и то не любые кодеки)."""
        return Path(self.original.name).suffix.lower() in {'.mp4', '.m4v', '.webm'}

    def processed_files(self):
        return [self.slowed, self.skeleton, self.thumbnail, self.pose_data]

    def clear_results(self):
        """Удаляет результаты прошлой обработки (перед повторной обработкой/удалением)."""
        for f in self.processed_files():
            if f:
                f.delete(save=False)
        for report in JumpReport.objects.filter(video=self):
            report.delete()

    def delete(self, *args, **kwargs):
        self.clear_results()
        if self.original:
            self.original.delete(save=False)
        return super().delete(*args, **kwargs)


class JumpReport(models.Model):
    """Протокол элемента + результат модели №2.

    Тексты НЕ хранятся: только коды и числа. Отчёт на нужном языке собирает presenters.py,
    поэтому один отчёт можно показать на любом из языков сайта.
    """

    class Verdict(models.TextChoices):
        PERFECT = 'perfect', _('Jump performed perfectly')
        CLEAN = 'clean', _('Jump counted, with minor flaws')
        ERRORS = 'errors', _('Jump with errors')
        FALL = 'fall', _('Fall')
        POPPED = 'popped', _('Popped jump')
        ABORTED = 'aborted', _('Jump not performed')
        NO_JUMP = 'no_jump', _('No jump in the video')
        UNKNOWN = 'unknown', _('Could not be assessed')

    video = models.OneToOneField(Video, on_delete=models.CASCADE, related_name='report')

    declared_jump = models.CharField(_('Declared'), max_length=4, blank=True)
    # Что пытались прыгнуть (тип по заходу/толчку + обороты) — по нему базовая стоимость
    recognized_jump = models.CharField(_('Recognised'), max_length=4, blank=True)
    recognition_confidence = models.FloatField(default=0.0)
    recognition = models.JSONField(default=list, blank=True)   # [{'code', 'params'}]
    executed_jump = models.CharField(_('Performed'), max_length=4, blank=True)
    rotation_direction = models.CharField(max_length=3, blank=True)   # итог: 'ccw' | 'cw'
    info_marks = models.CharField(_('Marks (q, <, <<, F)'), max_length=20, blank=True)

    base_value_declared = models.DecimalField(max_digits=5, decimal_places=2)
    base_value = models.DecimalField(_('Base value'), max_digits=5, decimal_places=2)
    goe = models.SmallIntegerField('GOE', default=0)
    goe_value = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    deductions = models.DecimalField(_('Deductions'), max_digits=5, decimal_places=2, default=0)
    total = models.DecimalField(_('Score'), max_digits=5, decimal_places=2)

    verdict = models.CharField(max_length=10, choices=Verdict.choices)
    strengths = models.JSONField(_('Strengths (codes)'), default=list, blank=True)
    warnings = models.JSONField(_('Warnings (codes)'), default=list, blank=True)

    # Фазы (секунды реального времени), метрики и ряды для графиков
    takeoff_time = models.FloatField(null=True, blank=True)
    landing_time = models.FloatField(null=True, blank=True)
    phases = models.JSONField(default=dict, blank=True)
    # Элементы без оценки: вращения, дорожки, кораблик, бауэр — только интервалы времени
    elements = models.JSONField(default=list, blank=True)
    metrics = models.JSONField(default=dict, blank=True)
    series = models.JSONField(default=dict, blank=True)
    models_info = models.JSONField(_('Model versions'), default=dict, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = _('Jump report')
        verbose_name_plural = _('Jump reports')

    def __str__(self):
        return f'{self.video.title}: {self.total}'

    @property
    def chart_dir(self) -> str:
        return f'charts/{self.pk}'

    def delete(self, *args, **kwargs):
        # графики рендерятся отдельно для каждого языка: charts/<pk>/<lang>.png
        from django.core.files.storage import default_storage
        try:
            _dirs, files = default_storage.listdir(self.chart_dir)
            for name in files:
                default_storage.delete(f'{self.chart_dir}/{name}')
        except (FileNotFoundError, NotImplementedError):
            pass
        return super().delete(*args, **kwargs)


class JumpError(models.Model):
    """Отдельная ошибка. Времена — реальные секунды исходника. Тексты — в presenters.py."""

    class Severity(models.TextChoices):
        CRITICAL = 'critical', _('Major error')
        MAJOR = 'major', _('Significant error')
        MINOR = 'minor', _('Minor flaw')
        INFO = 'info', _('Remark')

    report = models.ForeignKey(JumpReport, on_delete=models.CASCADE, related_name='errors')
    code = models.CharField(max_length=20)
    severity = models.CharField(max_length=10, choices=Severity.choices)
    start_time = models.FloatField()
    end_time = models.FloatField()
    goe_reduction = models.SmallIntegerField(default=0)
    detail = models.JSONField(default=dict, blank=True)   # {'code': ..., 'params': {...}}
    confidence = models.FloatField(default=1.0)

    class Meta:
        ordering = ['start_time']
        verbose_name = _('Error')
        verbose_name_plural = _('Errors')

    def __str__(self):
        return self.code


class Observation(models.Model):
    """Ручная разметка наблюдения (параметра) попытки: видимость, результат, момент.

    Автоматическая оценка не хранится здесь — она вычисляется из JumpReport. Запись есть
    только если пользователь что-то отметил вручную; она важнее автоматики.
    """

    class State(models.TextChoices):
        EVALUATED = 'evaluated', _('Evaluated')
        POOR = 'poor', _('Poorly visible')
        NOT_EVALUATED = 'not_evaluated', _('Not evaluated')

    video = models.ForeignKey(Video, on_delete=models.CASCADE, related_name='observations')
    key = models.CharField(max_length=40)              # см. assessment/observations.CATALOG
    state = models.CharField(max_length=14, choices=State.choices, blank=True)
    flagged = models.BooleanField(null=True, blank=True)   # ручной вывод: есть ли проблема
    reason = models.CharField(_('Reason'), max_length=200, blank=True)
    time_s = models.FloatField(null=True, blank=True)       # момент, секунды исходного видео
    updated_by = models.ForeignKey('auth.User', null=True, blank=True, on_delete=models.SET_NULL)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = [('video', 'key')]
        verbose_name = _('Observation mark')
        verbose_name_plural = _('Observation marks')

    def __str__(self):
        return f'{self.video_id}:{self.key}={self.state}'


class CoachNote(models.Model):
    """Заметка к попытке, при желании привязанная к моменту видео."""
    video = models.ForeignKey(Video, on_delete=models.CASCADE, related_name='notes_list')
    author = models.ForeignKey('auth.User', null=True, blank=True, on_delete=models.SET_NULL)
    author_name = models.CharField(_('Author'), max_length=150, blank=True)
    text = models.TextField(_('Text'))
    time_s = models.FloatField(_('Moment, s'), null=True, blank=True)  # секунды исходного видео
    is_recommendation = models.BooleanField(_('Main tip for the next attempt'), default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['time_s', 'created_at']
        verbose_name = _('Note')
        verbose_name_plural = _('Notes')

    def __str__(self):
        return self.text[:40]

    @property
    def author_display(self) -> str:
        if self.author:
            return self.author.get_full_name() or self.author.get_username()
        return self.author_name

    @property
    def by_coach(self) -> bool:
        """Роль тренера = группа «coach» (или право analyzer.coach_notes)."""
        user = self.author
        return bool(user and (user.groups.filter(name__iexact='coach').exists()
                              or user.has_perm('analyzer.coach_notes')))


class AssistantJob(models.Model):
    """Разбор прыжка Тони в фоне: «смотрю видео и вернусь с ответом».

    Поток пишет сюда этап и результат; переписку в сессии обновляет запрос посетителя
    (`/assistant/job/<id>/` или история), а не поток — так сессия не перезаписывается гонкой.
    Кадры видео здесь не хранятся (только подписи моментов)."""

    class Status(models.TextChoices):
        RUNNING = 'running', 'running'
        DONE = 'done', 'done'
        FAILED = 'failed', 'failed'
        DELIVERED = 'delivered', 'delivered'

    session_key = models.CharField(max_length=40, db_index=True)
    user = models.ForeignKey('auth.User', null=True, blank=True, on_delete=models.CASCADE, related_name='+')
    video = models.ForeignKey(Video, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.RUNNING)
    stage = models.CharField(max_length=10, default='analysis')     # analysis | frames | writing
    language = models.CharField(max_length=10, default='en')
    message = models.JSONField(default=dict)    # сообщение пользователя (текст, флаги, данные анализа)
    context = models.JSONField(default=list)    # история переписки на момент отправки
    reply = models.JSONField(null=True, blank=True)
    error = models.CharField(max_length=20, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.pk} {self.status}'
