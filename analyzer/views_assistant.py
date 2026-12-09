"""Чат с ИИ-помощником: история в сессии, отправка сообщения, новая переписка (JSON)."""
import json
import time

from django.http import JsonResponse
from django.utils.translation import gettext as _
from django.views.decorators.http import require_GET, require_POST

from . import assistant
from .models import Video
from .permissions import can_view_video

MIN_INTERVAL_S = 2.0   # не чаще одного запроса к ИИ раз в 2 с на сессию

ERROR_TEXT = {
    'not_configured': lambda: _('The assistant is not set up yet: the server has no AI API key.'),
    'unavailable': lambda: _('The reply did not arrive. Your message is kept: try sending it again.'),
    'refused': lambda: _('The assistant cannot answer this message. Try rephrasing it.'),
    'too_long': lambda: _('The message is too long.'),
    'empty': lambda: _('Write a message first.'),
    'too_fast': lambda: _('Too many messages at once. Wait a couple of seconds and send again.'),
    'busy': lambda: _('Tony is still reviewing your jump. Wait for the answer, then write again.'),
    'no_analysis': lambda: _('This jump has no finished analysis yet, so there is nothing to review.'),
}


def _job_payload(request, job) -> dict:
    """Состояние разбора для браузера; готовый ответ сразу переносится в переписку."""
    from .models import AssistantJob
    if job.status == AssistantJob.Status.RUNNING:
        return {'ok': True, 'job': job.pk, 'status': 'running', 'stage': job.stage}
    if job.status == AssistantJob.Status.DONE:
        assistant.deliver(request.session, job)
        return {'ok': True, 'job': job.pk, 'status': 'done', 'reply': job.reply['text'],
                'with_analysis': True, 'with_frames': bool((job.message.get('user_msg') or {}).get('frames'))}
    if job.status == AssistantJob.Status.FAILED:
        # ошибка показывается один раз; текст пользователя возвращается для «Отправить снова»
        job.status = AssistantJob.Status.DELIVERED
        job.save(update_fields=['status'])
        code = job.error if job.error in ERROR_TEXT else 'unavailable'
        return {'ok': False, 'job': job.pk, 'status': 'failed', 'error': code, 'message': ERROR_TEXT[code](),
                'text': job.message.get('text', ''), 'video': job.video_id}
    return {'ok': True, 'job': job.pk, 'status': 'delivered'}


def _review_video(request, video_id):
    """Видео для разбора: видно посетителю и есть отчёт. None — не прикладываем."""
    from .models import JumpReport
    video = Video.objects.filter(pk=video_id).select_related('owner').first()
    if video is None or not can_view_video(request.user, video):
        return None, False
    return video, JumpReport.objects.filter(video=video).exists()


def _error(code: str, status: int) -> JsonResponse:
    return JsonResponse({'ok': False, 'error': code, 'message': ERROR_TEXT[code]()}, status=status)


@require_GET
def assistant_history(request):
    pending = None
    job = assistant.pending_job(request.session)
    if job is not None:
        pending = _job_payload(request, job)      # готовый ответ попадёт в историю ниже
    return JsonResponse({'ok': True, 'messages': assistant.public(assistant.history(request.session)),
                         'pending': pending})


@require_GET
def assistant_job(request, pk):
    from .models import AssistantJob
    job = AssistantJob.objects.filter(pk=pk, session_key=request.session.session_key or '-').first()
    if job is None:
        return JsonResponse({'ok': False, 'error': 'not_found'}, status=404)
    data = _job_payload(request, job)
    return JsonResponse(data, status=200 if data['ok'] else (422 if data.get('error') == 'refused' else 503))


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
    from .models import AssistantJob
    running = assistant.pending_job(request.session)
    if running is not None and running.status == AssistantJob.Status.RUNNING:
        return _error('busy', 409)
    request.session['assistant_last'] = now
    video = None
    if payload.get('attach_video'):
        # Разбор прыжка: числа отчёта (если посетитель видит видео) и, для своего видео,
        # ключевые кадры (assistant.can_send_frames); файл видео остаётся на сайте
        video, has_report = _review_video(request, payload['attach_video'])
        if video is not None and not has_report:
            return _error('no_analysis', 400)
    profile = None
    if payload.get('attach_profile') and request.user.is_authenticated:
        # Только разделы, разрешённые в настройках приватности (profiles.ai_context)
        from profiles.ai_context import build
        profile = build(request.user)
    if video is not None:
        # «Смотрю видео и вернусь»: разбор в фоне, браузер опрашивает /assistant/job/<id>/
        job = assistant.start_review(request.session, text, video, profile, request.user)
        data = _job_payload(request, job)
        return JsonResponse(data, status=200 if data['ok'] else (422 if data.get('error') == 'refused' else 503))
    try:
        reply = assistant.ask(request.session, text, video, profile, viewer=request.user)
    except assistant.AssistantError as exc:
        return _error(exc.code, 503 if exc.code != 'refused' else 422)
    return JsonResponse({'ok': True, 'reply': reply['text'], 'with_analysis': video is not None,
                         'with_profile': profile is not None})


@require_POST
def assistant_reset(request):
    assistant.reset(request.session)
    return JsonResponse({'ok': True})
