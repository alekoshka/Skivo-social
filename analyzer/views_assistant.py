"""Чат с ИИ-помощником: история в сессии, отправка сообщения, новая переписка (JSON)."""
import json
import time

from django.http import JsonResponse
from django.utils.translation import gettext as _
from django.views.decorators.http import require_GET, require_POST

from . import assistant
from .models import Video

MIN_INTERVAL_S = 2.0   # не чаще одного запроса к ИИ раз в 2 с на сессию

ERROR_TEXT = {
    'not_configured': lambda: _('The assistant is not set up yet: the server has no AI API key.'),
    'unavailable': lambda: _('The reply did not arrive. Your message is kept: try sending it again.'),
    'refused': lambda: _('The assistant cannot answer this message. Try rephrasing it.'),
    'too_long': lambda: _('The message is too long.'),
    'empty': lambda: _('Write a message first.'),
    'too_fast': lambda: _('Too many messages at once. Wait a couple of seconds and send again.'),
}


def _error(code: str, status: int) -> JsonResponse:
    return JsonResponse({'ok': False, 'error': code, 'message': ERROR_TEXT[code]()}, status=status)


@require_GET
def assistant_history(request):
    return JsonResponse({'ok': True, 'messages': assistant.public(assistant.history(request.session))})


@require_POST
def assistant_send(request):
    try:
        payload = json.loads(request.body or b'{}')
    except ValueError:
        payload = {}
    text = str(payload.get('text', '')).strip()
    if not text:
        return _error('empty', 400)
    if len(text) > assistant.conf()['MAX_MESSAGE_CHARS']:
        return _error('too_long', 400)
    now = time.time()
    if now - request.session.get('assistant_last', 0) < MIN_INTERVAL_S:
        return _error('too_fast', 429)
    request.session['assistant_last'] = now
    video = None
    if payload.get('attach_video'):
        # Только измерения отчёта этого видео; само видео остаётся на сайте
        video = Video.objects.filter(pk=payload['attach_video']).first()
    try:
        reply = assistant.ask(request.session, text, video)
    except assistant.AssistantError as exc:
        return _error(exc.code, 503 if exc.code != 'refused' else 422)
    return JsonResponse({'ok': True, 'reply': reply['text'], 'with_analysis': video is not None})


@require_POST
def assistant_reset(request):
    assistant.reset(request.session)
    return JsonResponse({'ok': True})
