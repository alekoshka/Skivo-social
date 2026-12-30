import math
import tempfile
from pathlib import Path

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
    if 'visibility' in form.fields and profile is not None and profile.privacy_limited:
        form.fields['visibility'].choices = [
            c for c in Video.Visibility.choices if c[0] == Video.Visibility.PRIVATE]


class VideoUploadForm(AthleteNameMixin):
    """Authenticated upload: all new videos are private by default."""
    authorized_video = forms.BooleanField(
        label=_('I have permission from everyone shown (and their guardians where required) to upload and analyze this video.'))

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
            self.fields['visibility'].initial = Video.Visibility.PRIVATE
            self.fields['visibility'].choices = [
                c for c in Video.Visibility.choices if c[0] == Video.Visibility.PRIVATE]
            if self.profile.rotation_direction:
                self.fields['rotation_direction'].initial = self.profile.rotation_direction
            self.fields['athlete_name'].help_text = _(
                'Leave empty for your own jump. Successful attempts of the same skater are used '
                'for comparison.')

    def save(self, commit=True):
        if self.profile is not None:
            self.instance.owner = self.user
            self.instance.visibility = Video.Visibility.PRIVATE
            if not (self.cleaned_data.get('athlete_name') or '').strip():
                self.instance.athlete = self.profile.get_athlete()
                return forms.ModelForm.save(self, commit)
        return super().save(commit)

    def clean_original(self):
        f = self.cleaned_data['original']
        if not f:
            return f
        limit = getattr(settings, 'MAX_UPLOAD_MB', 100)
        if f.size > limit * 1024 * 1024:
            raise forms.ValidationError(_('The file is larger than %(limit)s MB.') % {'limit': limit})
        from .services import ffmpeg
        import os
        temp_path = None
        try:
            f.seek(0)
            header = f.read(32)
            f.seek(0)
            suffix = Path(f.name).suffix.lower()
            iso = suffix in ('.mp4', '.mov', '.m4v') and header[4:8] in (
                b'ftyp', b'moov', b'mdat', b'wide', b'free')
            avi = suffix == '.avi' and header[:4] == b'RIFF' and header[8:12] == b'AVI '
            ebml = suffix in ('.webm', '.mkv') and header.startswith(bytes.fromhex('1a45dfa3'))
            if not (iso or avi or ebml):
                raise ValueError('not a supported video container')
            if hasattr(f, 'temporary_file_path'):
                source = f.temporary_file_path()
            else:
                with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
                    temp_path = tmp.name
                    for chunk in f.chunks():
                        tmp.write(chunk)
                source = temp_path
            info = ffmpeg.probe(source)
            if (not math.isfinite(info.duration) or not math.isfinite(info.fps)
                    or info.duration <= 0 or info.fps <= 0 or info.width <= 0 or info.height <= 0
                    or info.frame_count <= 0):
                raise ValueError('invalid video metadata')
        except Exception as exc:
            raise forms.ValidationError(_('Upload a valid, supported video file.')) from exc
        finally:
            f.seek(0)
            if temp_path:
                os.unlink(temp_path)
        conf = settings.ANALYZER
        max_s = conf.get('MAX_VIDEO_SECONDS', 30)
        if info.duration > max_s:
            raise forms.ValidationError(_(
                'The video is %(duration)s s long; at most %(max)s s is allowed. Trim it to '
                'one jump (from the last entry steps to the end of the exit).') % {
                    'duration': round(info.duration), 'max': max_s})
        if (info.width * info.height > conf.get('MAX_VIDEO_PIXELS', 1920 * 1080)
                or info.fps > conf.get('MAX_VIDEO_FPS', 240)
                or info.frame_count > conf.get('MAX_VIDEO_FRAMES', 3600)):
            raise forms.ValidationError(_('Video resolution or frame count is too high. Record a shorter Full HD or smaller clip.'))
        return f


class VideoEditForm(AthleteNameMixin):
    """Редактирование описания (без повторной обработки). Видимость — только у своих видео."""
    share_confirmation = forms.BooleanField(required=False,
        label=_('I have permission from everyone shown (and their guardians where required) to share this video.'))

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

    def clean(self):
        data = super().clean()
        if data.get('visibility') in (Video.Visibility.PUBLIC, Video.Visibility.FOLLOWERS) and not data.get('share_confirmation'):
            self.add_error('share_confirmation', _('Confirm permission before sharing a video.'))
        return data


class ReprocessForm(forms.ModelForm):
    """Повторная обработка с другими параметрами замедления/прыжка."""
    class Meta:
        model = Video
        fields = ['declared_jump', 'rotation_direction', 'slowmo_factor', 'interpolation']
        widgets = {'slowmo_factor': forms.NumberInput(attrs={'step': 0.5, 'min': 2, 'max': 16})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _auto_jump_choices(self)
