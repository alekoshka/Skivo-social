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

    def save(self, commit=True):
        self.instance.athlete = Athlete.by_name(self.cleaned_data.get('athlete_name'))
        return super().save(commit)


class VideoUploadForm(AthleteNameMixin):
    class Meta:
        model = Video
        fields = ['title', 'declared_jump', 'rotation_direction',
                  'slowmo_factor', 'interpolation', 'original', 'notes']
        widgets = {
            'notes': forms.Textarea(attrs={'rows': 2}),
            'slowmo_factor': forms.NumberInput(attrs={'step': 0.5, 'min': 2, 'max': 16}),
            'original': forms.ClearableFileInput(attrs={'accept': 'video/*'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _auto_jump_choices(self)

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
    """Редактирование описания (без повторной обработки)."""
    class Meta:
        model = Video
        fields = ['title', 'notes']
        widgets = {'notes': forms.Textarea(attrs={'rows': 3})}


class ReprocessForm(forms.ModelForm):
    """Повторная обработка с другими параметрами замедления/прыжка."""
    class Meta:
        model = Video
        fields = ['declared_jump', 'rotation_direction', 'slowmo_factor', 'interpolation']
        widgets = {'slowmo_factor': forms.NumberInput(attrs={'step': 0.5, 'min': 2, 'max': 16})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _auto_jump_choices(self)
