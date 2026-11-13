"""Страна по IP-адресу (офлайн-база DB-IP Country Lite, формат MaxMind .mmdb).

IP посетителей не отправляются во внешние сервисы — поиск идёт по локальному файлу.
База: «IP Geolocation by DB-IP» (https://db-ip.com), лицензия CC BY 4.0.
"""
from __future__ import annotations

import ipaddress
import logging
import threading
from functools import lru_cache

from django.conf import settings

log = logging.getLogger(__name__)
_lock = threading.Lock()
_reader = None
_reader_failed = False


def _get_reader():
    global _reader, _reader_failed
    if _reader is not None or _reader_failed:
        return _reader
    with _lock:
        if _reader is None and not _reader_failed:
            try:
                import maxminddb
                _reader = maxminddb.open_database(str(settings.GEOIP_DATABASE))
            except Exception as exc:  # нет файла/пакета — работаем без геолокации
                log.warning('GeoIP недоступен (%s): язык по умолчанию — английский', exc)
                _reader_failed = True
    return _reader


def reset_reader() -> None:
    """Сбросить кэш (после обновления базы)."""
    global _reader, _reader_failed
    with _lock:
        if _reader is not None:
            _reader.close()
        _reader, _reader_failed = None, False
    country_for_ip.cache_clear()


@lru_cache(maxsize=4096)
def country_for_ip(ip: str) -> str | None:
    """ISO-код страны ('FR') или None (локальный/неизвестный адрес)."""
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return None
    if not addr.is_global:
        return None
    reader = _get_reader()
    if reader is None:
        return None
    try:
        rec = reader.get(ip) or {}
    except Exception:
        return None
    return (rec.get('country') or {}).get('iso_code')


def client_ip(request) -> str:
    if getattr(settings, 'GEOIP_TRUST_X_FORWARDED_FOR', False):
        xff = request.META.get('HTTP_X_FORWARDED_FOR', '')
        if xff:
            return xff.split(',')[0].strip()
    return request.META.get('REMOTE_ADDR', '')


def language_for_country(country: str | None) -> str:
    """Язык по стране; для всех прочих стран — основной (английский)."""
    if country:
        lang = settings.GEOIP_COUNTRY_LANGUAGE.get(country.upper())
        if lang:
            return lang
    return settings.LANGUAGE_CODE
