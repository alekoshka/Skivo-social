"""Чат с ИИ-помощником: история в сессии, отправка сообщения, новая переписка (JSON)."""
import json
import time

from django.http import JsonResponse
from django.utils.translation import gettext as _
from django.views.decorators.http import require_GET, require_POST

from . import assistant
from .models import Video
from .security import account_ready, access_message, take_quota, ai_policy

MIN_INTERVAL_S = 2.0   # не чаще одного запроса к ИИ раз в 2 с на сессию

ERROR_TEXT = {
    'not_configured': lambda: _('The assistant is not set up yet: the server has no AI API key.'),
    'unavailable': lambda: _('The reply did not arrive. Your message is kept: try sending it again.'),
    'refused': lambda: _('The assistant cannot answer this message. Try rephrasing it.'),
    'too_long': lambda: _('The message is too long.'),
    'empty': lambda: _('Write a message first.'),
    'too_fast': lambda: _('Too many messages at once. Wait a couple of seconds and send again.'),
    'busy': lambda: _('Tony is still reviewing your jump. Wait for the answer, then write again.'),
    'access_required': lambda: access_message(),
    'consent_required': lambda: _('Confirm that your message and selected data may be sent to the external AI provider.'),
    'invalid_request': lambda: _('Invalid request.'),
    'not_found': lambda: _('No accessible jump was found.'),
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
    if video is None or video.owner_id != request.user.pk:
        return None, False
    return video, JumpReport.objects.filter(video=video).exists()


def _error(code: str, status: int) -> JsonResponse:
    return JsonResponse({'ok': False, 'error': code, 'message': ERROR_TEXT[code]()}, status=status)


def _ready(request):
    if not account_ready(request.user):
        return False
    # Reset old conversations after identity/consent or data-sharing settings change,
    # including sessions that were open on another device at the time.
    snapshot = ai_policy(request.user)
    if request.session.get('assistant_policy') != snapshot:
        assistant.reset(request.session)
        request.session['assistant_policy'] = snapshot
    return True


@require_GET
def assistant_history(request):
    if not _ready(request):
        return _error('access_required', 403)
    pending = None
    job = assistant.pending_job(request.session)
    if job is not None:
        pending = _job_payload(request, job)      # готовый ответ попадёт в историю ниже
    return JsonResponse({'ok': True, 'messages': assistant.public(assistant.history(request.session)),
                         'pending': pending})


@require_GET
def assistant_job(request, pk):
    if not _ready(request):
        return _error('access_required', 403)
    from .models import AssistantJob
    job = AssistantJob.objects.filter(pk=pk, user=request.user, session_key=request.session.session_key or '-').first()
    if job is None:
        return JsonResponse({'ok': False, 'error': 'not_found'}, status=404)
    data = _job_payload(request, job)
    return JsonResponse(data, status=200 if data['ok'] else (422 if data.get('error') == 'refused' else 503))


@require_POST
def assistant_send(request):
    if not _ready(request):
        return _error('access_required', 403)
    try:
        if len(request.body) > 16000:
            return _error('too_long', 413)
        payload = json.loads(request.body or b'{}')
    except ValueError:
        return _error('invalid_request', 400)
    if not isinstance(payload, dict) or not isinstance(payload.get('text'), str):
        return _error('invalid_request', 400)
    if payload.get('allow_external_ai') is not True:
        return _error('consent_required', 403)
    text = payload['text'].strip()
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
    if not take_quota(request.user, 'assistant-minute', 60, 5, 30) or not take_quota(
            request.user, 'assistant-day', 86400, 50, 300):
        return _error('too_fast', 429)
    request.session['assistant_last'] = now
    video = None
    if payload.get('attach_video'):
        # Разбор прыжка: числа отчёта (если посетитель видит видео) и, для своего видео,
        # ключевые кадры (assistant.can_send_frames); файл видео остаётся на сайте
        try:
            video_id = int(payload['attach_video'])
        except (TypeError, ValueError, OverflowError):
            return _error('invalid_request', 400)
        if not 0 < video_id < 2**63:
            return _error('invalid_request', 400)
        video, has_report = _review_video(request, video_id)
        if video is None:
            return _error('not_found', 404)
        if not has_report:
            return _error('no_analysis', 400)
    profile = None
    if payload.get('attach_profile') and request.user.is_authenticated:
        # Только разделы, разрешённые в настройках приватности (profiles.ai_context)
        from profiles.ai_context import build
        profile = build(request.user)
    if video is not None:
        # «Смотрю видео и вернусь»: разбор в фоне, браузер опрашивает /assistant/job/<id>/
        job = assistant.start_review(request.session, text, video, profile, request.user,
                                     include_frames=payload.get('include_frames') is True)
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
    if not request.user.is_authenticated:
        return _error('access_required', 403)
    assistant.reset(request.session)
    return JsonResponse({'ok': True})
