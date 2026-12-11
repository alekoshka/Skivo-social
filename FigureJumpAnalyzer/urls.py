from django.conf import settings
from django.contrib import admin
from django.urls import include, path

urlpatterns = [
    path('admin/', admin.site.urls),
    # Переключатель языка (POST: language, next) — сохраняет выбор в cookie
    path('i18n/', include('django.conf.urls.i18n')),
    # Вход/выход: логин и пароль Django + Google OAuth (django-allauth)
    path('accounts/', include('allauth.urls')),
    path('profile/', include('profiles.urls')),
    path('messages/', include('profiles.urls_chat')),
    path('', include('profiles.urls_feed')),
    path('', include('analyzer.urls')),
]

if settings.SERVE_MEDIA:
    # В разработке отдаём загруженные/обработанные видео самим Django — с поддержкой Range,
    # иначе браузер не может перематывать видео («Показать момент», синхронизация)
    from django.urls import re_path

    from analyzer.media_serve import serve as media_serve
    urlpatterns += [re_path(r'^%s(?P<path>.*)$' % settings.MEDIA_URL.lstrip('/'), media_serve,
                            {'document_root': settings.MEDIA_ROOT})]
