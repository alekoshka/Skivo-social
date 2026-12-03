"""Уведомления: на сайте (Notification) и, если пользователь включил, по почте.

В БД — только код и параметры; текст собирается функцией `text()` на языке показа.
Почта отправляется на языке получателя (Profile.language, иначе английский).
"""
from __future__ import annotations

import logging

from django.conf import settings
from django.core.mail import send_mail
from django.urls import reverse
from django.utils import translation
from django.utils.translation import gettext as _

from .models import Notification, Profile

log = logging.getLogger(__name__)

COACH_KINDS = {Notification.Kind.COACH_REQUEST, Notification.Kind.COACH_ACCEPTED,
               Notification.Kind.COACH_DECLINED, Notification.Kind.COACH_ENDED}


def get_profile(user) -> Profile:
    profile, _created = Profile.objects.get_or_create(user=user)
    return profile


def text(kind: str, params: dict) -> str:
    """Текст уведомления на активном языке."""
    p = {'name': params.get('name', ''), 'title': params.get('title', '')}
    texts = {
        Notification.Kind.COACH_REQUEST: _('%(name)s sent you a coaching request.'),
        Notification.Kind.COACH_ACCEPTED: _('%(name)s accepted your coaching request.'),
        Notification.Kind.COACH_DECLINED: _('%(name)s declined your coaching request.'),
        Notification.Kind.COACH_ENDED: _('%(name)s ended the coaching link.'),
        Notification.Kind.ANALYSIS_DONE: _('The analysis of “%(title)s” is ready.'),
        Notification.Kind.ANALYSIS_FAILED: _('The analysis of “%(title)s” failed.'),
        Notification.Kind.FOLLOW: _('%(name)s started following you.'),
        Notification.Kind.ASSISTANT_REPLY: _('Tony finished reviewing “%(title)s”. Open the chat to read the answer.'),
    }
    return texts.get(kind, kind) % p


def send(user, kind: str, params: dict | None = None, url: str = '') -> Notification | None:
    """Создать уведомление с учётом настроек пользователя. Ошибки почты не мешают действию."""
    params = params or {}
    profile = get_profile(user)
    coach = kind in COACH_KINDS
    inapp = profile.notify_coach_inapp if coach else profile.notify_analysis_inapp
    email = profile.notify_coach_email if coach else profile.notify_analysis_email
    if kind == Notification.Kind.FOLLOW:          # подписки — только на сайте
        inapp, email = profile.notify_follow_inapp, False
    note = None
    if inapp:
        note = Notification.objects.create(user=user, kind=kind, params=params, url=url)
    if email and user.email:
        lang = profile.language or settings.LANGUAGE_CODE
        try:
            with translation.override(lang):
                body = text(kind, params)
                if url:
                    body += '\n\n' + url
                send_mail(subject=f'Skivo: {body.splitlines()[0][:80]}',
                          message=body, from_email=None, recipient_list=[user.email])
        except Exception:  # noqa: BLE001 — почта необязательна
            log.exception('notification email failed')
    return note


def analysis_finished(video) -> None:
    """Вызывается конвейером обработки: владельцу видео — «анализ готов / ошибка»."""
    if not video.owner_id:
        return
    kind = (Notification.Kind.ANALYSIS_DONE if video.status == 'done'
            else Notification.Kind.ANALYSIS_FAILED)
    send(video.owner, kind, {'title': video.title}, reverse('analyzer:detail', args=[video.pk]))
