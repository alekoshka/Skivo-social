"""Выбор языка интерфейса.

Порядок: 1) язык, явно выбранный пользователем (cookie от переключателя языка);
2) язык страны по IP (settings.GEOIP_COUNTRY_LANGUAGE); 3) английский.
Заголовок Accept-Language намеренно не используется — так решил заказчик.
"""
from django.conf import settings
from django.utils import translation
from django.utils.cache import patch_vary_headers

from .geo import client_ip, country_for_ip, language_for_country


def supported(lang: str | None) -> str | None:
    codes = {code for code, _ in settings.LANGUAGES}
    if lang in codes:
        return lang
    return None


class GeoLocaleMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        country = None
        # Для проверки в разработке: ?geo=FR подменяет страну (только при DEBUG)
        if settings.DEBUG and request.GET.get('geo'):
            country = request.GET['geo'].upper()[:2]
        else:
            country = country_for_ip(client_ip(request))
        request.geo_country = country

        lang = supported(request.COOKIES.get(settings.LANGUAGE_COOKIE_NAME))
        request.language_source = 'cookie' if lang else 'geo' if country else 'default'
        if settings.DEBUG and request.GET.get('geo'):
            lang = None
            request.language_source = 'geo'
        lang = lang or language_for_country(country)

        translation.activate(lang)
        request.LANGUAGE_CODE = translation.get_language()
        response = self.get_response(request)
        patch_vary_headers(response, ('Cookie',))
        response.headers.setdefault('Content-Language', lang)
        translation.deactivate()
        return response
