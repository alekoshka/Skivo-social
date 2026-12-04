from django import forms
from django.conf import settings
from django.utils.translation import gettext_lazy as _

from .models import Athlete, Video
from .services.scoring import JUMP_CHOICES


def _auto_jump_choices(form):
    """Пустое значение — «распознать автоматически» (вместо «---------»)."""
    if 'declared_jump' in form.fields:
        form.fields['declared_jump'].choices = [('', _('Recognise automatically'))] + JUMP_CHOICES


class AthleteNameMixin(forms.ModelForm):
    """Спортсмен вводится текстом (с подсказками из справочника); при сохранении
    находится без учёта регистра или создаётся. Попытки сравниваются внутри спортсмена."""
    athlete_name = forms.CharField(
        label=_('Skater'), required=False, max_length=200,
        help_text=_('Successful attempts of the same skater are used for comparison.'),
        widget=forms.TextInput(attrs={'list': 'athlete-list', 'autocomplete': 'off'}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance and self.instance.athlete_id:
            self.fields['athlete_name'].initial = self.instance.athlete.name
        self.order_fields(['title', 'athlete_name'])

    def clean_athlete_name(self):
        """Спортсмен, привязанный к чужому профилю, недоступен: нельзя подмешать свои видео
        в его историю и сравнения."""
        name = ' '.join((self.cleaned_data.get('athlete_name') or '').split())
        if name:
            found = Athlete.objects.filter(name__iexact=name).select_related('profile').first()
            owner = getattr(getattr(found, 'profile', None), 'user_id', None) if found else None
            user = getattr(self, 'user', None) or getattr(self.instance, 'owner', None)
            if owner is not None and (user is None or owner != user.pk):
                raise forms.ValidationError(_('This skater name belongs to another user’s profile.'))
        return name

    def save(self, commit=True):
        self.instance.athlete = Athlete.by_name(self.cleaned_data.get('athlete_name'))
        return super().save(commit)


def _profile(user):
    if user is None or not user.is_authenticated:
        return None
    from profiles.notify import get_profile
    return get_profile(user)


def _limit_visibility(form, profile):
    """Несовершеннолетнему видео доступно только «мне и тренерам» (profiles, раздел 8)."""
    if 'visibility' in form.fields and profile is not None and profile.is_minor:
        form.fields['visibility'].choices = [
            c for c in Video.Visibility.choices if c[0] == Video.Visibility.PRIVATE]


class VideoUploadForm(AthleteNameMixin):
    """Загрузка. Вошедший пользователь становится владельцем; спортсмен по умолчанию — он сам,
    направление вращения и видимость — из профиля. Гостевая загрузка — как раньше (общая)."""
    class Meta:
        model = Video
        fields = ['title', 'declared_jump', 'rotation_direction', 'visibility',
                  'slowmo_factor', 'interpolation', 'original', 'notes']
        widgets = {
            'notes': forms.Textarea(attrs={'rows': 2}),
            'slowmo_factor': forms.NumberInput(attrs={'step': 0.5, 'min': 2, 'max': 16}),
            'original': forms.ClearableFileInput(attrs={'accept': 'video/*'}),
        }

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        _auto_jump_choices(self)
        self.user = user if user is not None and user.is_authenticated else None
        self.profile = _profile(self.user)
        if self.profile is None:
            del self.fields['visibility']
        else:
            self.fields['visibility'].initial = self.profile.effective_video_visibility
            _limit_visibility(self, self.profile)
            if self.profile.rotation_direction:
                self.fields['rotation_direction'].initial = self.profile.rotation_direction
            self.fields['athlete_name'].help_text = _(
                'Leave empty for your own jump. Successful attempts of the same skater are used '
                'for comparison.')

    def save(self, commit=True):
        if self.profile is not None:
            self.instance.owner = self.user
            if self.profile.is_minor:
                self.instance.visibility = Video.Visibility.PRIVATE
            if not (self.cleaned_data.get('athlete_name') or '').strip():
                self.instance.athlete = self.profile.get_athlete()
                return forms.ModelForm.save(self, commit)
        return super().save(commit)

    def clean_original(self):
        f = self.cleaned_data['original']
        limit = getattr(settings, 'MAX_UPLOAD_MB', 500)
        if f and f.size > limit * 1024 * 1024:
            raise forms.ValidationError(_('The file is larger than %(limit)s MB.') % {'limit': limit})
        max_s = settings.ANALYZER.get('MAX_VIDEO_SECONDS')
        if f and max_s and hasattr(f, 'temporary_file_path'):
            from .services import ffmpeg
            try:
                duration = ffmpeg.probe(f.temporary_file_path()).duration
            except Exception:
                duration = None
            if duration and duration > max_s:
                raise forms.ValidationError(_(
                    'The video is %(duration)s s long; at most %(max)s s is allowed. Trim it to '
                    'one jump (from the last entry steps to the end of the exit).') % {
                        'duration': round(duration), 'max': max_s})
        return f


class VideoEditForm(AthleteNameMixin):
    """Редактирование описания (без повторной обработки). Видимость — только у своих видео."""
    class Meta:
        model = Video
        fields = ['title', 'visibility', 'notes']
        widgets = {'notes': forms.Textarea(attrs={'rows': 3})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if not self.instance.owner_id:
            del self.fields['visibility']
        else:
            profile = _profile(self.instance.owner)
            _limit_visibility(self, profile)


class ReprocessForm(forms.ModelForm):
    """Повторная обработка с другими параметрами замедления/прыжка."""
    class Meta:
        model = Video
        fields = ['declared_jump', 'rotation_direction', 'slowmo_factor', 'interpolation']
        widgets = {'slowmo_factor': forms.NumberInput(attrs={'step': 0.5, 'min': 2, 'max': 16})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _auto_jump_choices(self)
