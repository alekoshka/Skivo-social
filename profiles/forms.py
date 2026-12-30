"""Формы профиля: шаги знакомства, настройки, аватар, тренеры, цели, удаление аккаунта."""
from __future__ import annotations

from datetime import date

from django import forms
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.validators import UnicodeUsernameValidator
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from analyzer.services.scoring import JUMP_CHOICES

from .avatars import process_avatar
from .models import CoachLink, Profile, TrainingGoal, conf

User = get_user_model()

DATE_WIDGET = forms.DateInput(attrs={'type': 'date'}, format='%Y-%m-%d')


class UserNamesForm(forms.ModelForm):
    """Имя, фамилия и username — поля стандартной модели пользователя."""
    username = forms.CharField(label=_('Username'), max_length=150,
                               validators=[UnicodeUsernameValidator()],
                               help_text=_('Letters, digits and @/./+/-/_ only.'))

    class Meta:
        model = User
        fields = ['first_name', 'last_name', 'username']

    def clean_username(self):
        name = self.cleaned_data['username'].strip()
        if User.objects.filter(username__iexact=name).exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError(_('This username is already taken.'))
        return name


def username_problem(name: str, user=None) -> str | None:
    """Почему имя пользователя не подходит (текст) или None, если свободно и допустимо."""
    name = (name or '').strip()
    if not name:
        return str(_('Enter a username.'))
    try:
        if len(name) > 150:
            raise forms.ValidationError('too long')
        UnicodeUsernameValidator()(name)
    except forms.ValidationError:
        return str(_('Letters, digits and @/./+/-/_ only.'))
    qs = User.objects.filter(username__iexact=name)
    if user is not None and user.pk:
        qs = qs.exclude(pk=user.pk)
    if qs.exists():
        return str(_('This username is already taken.'))
    return None


class AccountBasicsForm(forms.ModelForm):
    """«Имя и фамилия» одним полем (как в макете) + имя пользователя. Хранится в first/last_name."""
    full_name = forms.CharField(label=_('Full name'), max_length=150, required=False,
                                widget=forms.TextInput(attrs={'autocomplete': 'name'}))
    username = forms.CharField(label=_('Username'), max_length=150,
                               validators=[UnicodeUsernameValidator()],
                               help_text=_('Letters, digits and @/./+/-/_ only.'))

    class Meta:
        model = User
        fields = ['username']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk:
            self.fields['full_name'].initial = self.instance.get_full_name()
        self.order_fields(['full_name', 'username'])

    def clean_username(self):
        name = self.cleaned_data['username'].strip()
        if User.objects.filter(username__iexact=name).exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError(_('This username is already taken.'))
        return name

    def save(self, commit=True):
        # «Анна Смирнова» → имя «Анна», фамилия «Смирнова»; одно слово — только имя
        first, _sep, last = ' '.join(self.cleaned_data.get('full_name', '').split()).partition(' ')
        self.instance.first_name, self.instance.last_name = first[:150], last[:150]
        return super().save(commit)


class RoleForm(forms.ModelForm):
    class Meta:
        model = Profile
        fields = ['role']
        widgets = {'role': forms.RadioSelect}

    def clean_role(self):
        role = self.cleaned_data['role']
        if role != Profile.Role.COACH and self.instance.pk and CoachLink.objects.filter(
                coach=self.instance.user, status=CoachLink.Status.ACCEPTED).exists():
            raise forms.ValidationError(
                _('You still coach athletes. End those links before changing the role.'))
        return role


class AboutForm(forms.ModelForm):
    class Meta:
        model = Profile
        fields = ['bio', 'country', 'city', 'birth_date']
        widgets = {'bio': forms.Textarea(attrs={'rows': 3, 'maxlength': 500}),
                   'birth_date': DATE_WIDGET}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk and self.instance.birth_date:
            self.fields['birth_date'].disabled = True
            self.fields['birth_date'].help_text = _('Contact support to correct your date of birth.')

    def clean_birth_date(self):
        d = self.cleaned_data.get('birth_date')
        if d and (d > date.today() or d.year < 1900):
            raise forms.ValidationError(_('Enter a real date of birth.'))
        return d


class OnboardingAboutForm(AboutForm):
    """Шаг «Ваш профиль»: о себе, страна и (необязательно) дата рождения — для защиты юных."""
    class Meta(AboutForm.Meta):
        fields = ['bio', 'country', 'birth_date']
        widgets = {'bio': forms.Textarea(attrs={'rows': 2, 'maxlength': 500}), 'birth_date': DATE_WIDGET}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['country'].widget.attrs.update({'autocomplete': 'country-name'})
        self.fields['birth_date'].help_text = _(
            'Never shown to others; used only to protect young skaters.')


class SportForm(forms.ModelForm):
    learning_jumps = forms.MultipleChoiceField(
        label=_('Jumps I am learning'), choices=JUMP_CHOICES, required=False,
        widget=forms.CheckboxSelectMultiple)

    class Meta:
        model = Profile
        fields = ['discipline', 'rank', 'skating_since', 'rotation_direction',
                  'height_cm', 'weight_kg', 'learning_jumps']
        widgets = {'skating_since': forms.NumberInput(attrs={'min': 1950, 'max': 2100}),
                   'height_cm': forms.NumberInput(attrs={'min': 80, 'max': 230}),
                   'weight_kg': forms.NumberInput(attrs={'min': 15, 'max': 200})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['height_cm'].help_text = _('Optional. Only you see it unless you share it with a coach.')
        self.fields['weight_kg'].help_text = _('Optional. Only you see it unless you share it with a coach.')

    def clean_skating_since(self):
        year = self.cleaned_data.get('skating_since')
        if year and year > date.today().year:
            raise forms.ValidationError(_('The year cannot be in the future.'))
        return year


class AvatarForm(forms.Form):
    # Проверяем размер перед декодированием; process_avatar ограничивает форматы явно.
    avatar = forms.FileField(label=_('Avatar'),
                              widget=forms.ClearableFileInput(attrs={'accept': 'image/jpeg,image/png,image/webp'}))

    def clean_avatar(self):
        f = self.cleaned_data['avatar']
        limit = conf()['AVATAR_MAX_MB']
        if f.size > limit * 1024 * 1024:
            raise forms.ValidationError(_('The file is larger than %(limit)s MB.') % {'limit': limit})
        try:
            return process_avatar(f)
        except ValueError as exc:
            raise forms.ValidationError(_('Upload a JPEG, PNG or WebP image.')) from exc


class OptionalAvatarForm(AvatarForm):
    """Фото в анкете и в редактировании профиля: можно не выбирать."""
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['avatar'].required = False

    def clean_avatar(self):
        if not self.cleaned_data.get('avatar'):
            return None
        return super().clean_avatar()


class PreferencesForm(forms.ModelForm):
    language = forms.ChoiceField(label=_('Interface language'), required=False)

    class Meta:
        model = Profile
        fields = ['language', 'theme']
        widgets = {'theme': forms.RadioSelect}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['language'].choices = [('', _('Automatic (by country)'))] + list(settings.LANGUAGES)


class NotificationsForm(forms.ModelForm):
    class Meta:
        model = Profile
        fields = ['notify_coach_inapp', 'notify_coach_email',
                  'notify_analysis_inapp', 'notify_analysis_email', 'notify_follow_inapp']


class PrivacyForm(forms.ModelForm):
    class Meta:
        model = Profile
        fields = ['profile_visibility', 'default_video_visibility', 'messages_from', 'ai_use_profile',
                  'ai_use_stats', 'ai_use_goals', 'ai_use_coach_notes']
        widgets = {'profile_visibility': forms.RadioSelect, 'default_video_visibility': forms.RadioSelect}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.privacy_limited:
            # несовершеннолетний: профиль и видео — только приватные
            for name in ('profile_visibility', 'default_video_visibility'):
                self.fields[name].choices = [c for c in self.fields[name].choices
                                             if c[0] == Profile.Visibility.PRIVATE]
        if self.instance.restricted:
            for name in ('ai_use_profile', 'ai_use_stats', 'ai_use_goals', 'ai_use_coach_notes'):
                self.fields[name].disabled = True


class GuardianConsentForm(forms.ModelForm):
    confirm = forms.BooleanField(
        label=_('Request a review of parent or guardian consent. A Skivo administrator must '
                'independently confirm consent before restricted features become available.'))

    class Meta:
        model = Profile
        fields = ['guardian_name', 'guardian_email']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['guardian_name'].required = True
        self.fields['guardian_email'].required = True

    def clean_guardian_email(self):
        email = self.cleaned_data['guardian_email'].strip().lower()
        own = (self.instance.user.email or '').lower()
        if own and email == own:
            raise forms.ValidationError(_('Enter the parent’s or guardian’s own email, not yours.'))
        return email

    def save(self, commit=True):
        self.instance.guardian_consent_at = timezone.now()
        self.instance.guardian_verified_at = None
        return super().save(commit)


class CoachRequestForm(forms.Form):
    username = forms.CharField(label=_('Username'), max_length=150)
    message = forms.CharField(label=_('Message (optional)'), max_length=300, required=False,
                              widget=forms.Textarea(attrs={'rows': 2, 'maxlength': 300}))


class SharingForm(forms.ModelForm):
    class Meta:
        model = CoachLink
        fields = ['share_profile', 'share_stats', 'share_videos', 'share_goals', 'share_physical']


class GoalForm(forms.ModelForm):
    jump = forms.ChoiceField(label=_('Jump'), required=False)

    class Meta:
        model = TrainingGoal
        fields = ['title', 'jump', 'target_clean', 'deadline']
        widgets = {'deadline': DATE_WIDGET}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['jump'].choices = [('', _('Any jump / not a jump goal'))] + JUMP_CHOICES
        self.fields['target_clean'].help_text = _(
            'With a jump chosen, progress counts your clean attempts analysed after the goal was created.')

    def clean(self):
        data = super().clean()
        if data.get('target_clean') and not data.get('jump'):
            self.add_error('jump', _('Choose the jump to count clean attempts.'))
        return data


class DeleteAccountForm(forms.Form):
    confirm_username = forms.CharField(label=_('Type your username to confirm'), max_length=150)
    password = forms.CharField(label=_('Password'), required=False, widget=forms.PasswordInput)

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        if not user.has_usable_password():
            del self.fields['password']   # вход только через Google

    def clean(self):
        data = super().clean()
        if data.get('confirm_username') != self.user.get_username():
            self.add_error('confirm_username', _('The username does not match.'))
        if 'password' in self.fields and not self.user.check_password(data.get('password') or ''):
            self.add_error('password', _('Wrong password.'))
        return data


class MessageForm(forms.Form):
    text = forms.CharField(label=_('Message'), max_length=2000, strip=True,
                           widget=forms.Textarea(attrs={'rows': 1, 'maxlength': 2000}))
