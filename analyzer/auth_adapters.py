"""Настройка поведения django-allauth для входа на сайт.

- Регистрация по логину, email и паролю — /accounts/signup/ (выключается
  ACCOUNT_PASSWORD_SIGNUP_OPEN = False). После регистрации — сразу вход и анкета профиля.
- Первый вход через Google создаёт связанный Django-аккаунт средствами allauth; повторный
  вход с тем же Google-аккаунтом (тот же uid) находит того же пользователя.
- Связывание Google-аккаунта с существующим пользователем по совпавшему email выключено
  в настройках (SOCIALACCOUNT_EMAIL_AUTHENTICATION*) — стандартная защита allauth.
"""
from allauth.account.adapter import DefaultAccountAdapter
from allauth.socialaccount.adapter import DefaultSocialAccountAdapter
from allauth.socialaccount.models import SocialApp
from django.conf import settings
from django.http import Http404
from django.urls import reverse
from django.utils.http import urlencode


class ProviderNotConfigured(SocialApp.DoesNotExist, Http404):
    """Нет ключей провайдера: /accounts/google/... отвечает 404, а не 500."""


class AccountAdapter(DefaultAccountAdapter):
    def is_open_for_signup(self, request):
        return getattr(settings, 'ACCOUNT_PASSWORD_SIGNUP_OPEN', True)

    def post_login(self, request, user, **kwargs):
        """Сразу после регистрации по почте → «Проверьте почту»; первый вход (профиль ещё не
        заполнен) → пошаговое знакомство; затем туда, куда шёл."""
        response = super().post_login(request, user, **kwargs)
        if getattr(response, 'status_code', None) != 302:
            return response
        from profiles.models import Profile
        profile = Profile.objects.filter(user=user).only('onboarding').first()
        if profile and profile.onboarding == Profile.Onboarding.PENDING:
            nxt = urlencode({'next': response['Location']})
            # регистрация по почте (не через Google): сначала экран «Проверьте почту»
            # (kwargs['email'] у обычной регистрации allauth не заполняет — берём email пользователя)
            target = 'profiles:check_email' if kwargs.get('signup') and user.email \
                and not (kwargs.get('signal_kwargs') or {}).get('sociallogin') else 'profiles:onboarding'
            response['Location'] = f"{reverse(target)}?{nxt}"
        return response

    def get_email_verification_redirect_url(self, email_address):
        """Ссылка из письма: «Skivo откроется сразу на следующем шаге» — анкета, если не пройдена."""
        from profiles.models import Profile
        profile = Profile.objects.filter(user=email_address.user).only('onboarding').first()
        if profile and profile.onboarding == Profile.Onboarding.PENDING:
            return reverse('profiles:onboarding')
        return super().get_email_verification_redirect_url(email_address)


class SocialAccountAdapter(DefaultSocialAccountAdapter):
    def is_open_for_signup(self, request, sociallogin):
        return getattr(settings, 'GOOGLE_OAUTH_ENABLED', False)

    def get_app(self, request, provider, client_id=None):
        try:
            return super().get_app(request, provider, client_id=client_id)
        except SocialApp.DoesNotExist:
            raise ProviderNotConfigured(provider) from None
