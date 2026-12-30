from django.utils.translation import gettext as _


def assistant(request):
    """Строки для окна ИИ-помощника (assistant.js) — на языке страницы, и список прыжков для
    разбора: свои готовые видео с отчётом (новые сверху)."""
    videos = []
    frames_allowed = False
    user = getattr(request, 'user', None)
    if user is not None and user.is_authenticated:
        from .assistant import conf, vision_enabled
        from .security import account_ready
        from profiles.notify import get_profile
        p = get_profile(user)
        frames_allowed = account_ready(user) and not p.is_minor and vision_enabled()
        from .models import Video
        videos = list(Video.objects.filter(owner=user, status=Video.Status.DONE, report__isnull=False)
                      .select_related('report').order_by('-created_at')[:conf()['MAX_RECENT_VIDEOS']])
    return {'assistant_frames_allowed': frames_allowed, 'assistant_videos': videos, 'assistant_i18n': {
        'with_analysis': _('Analysis results attached'),
        'with_frames': _('Analysis and key frames attached'),
        'network': _('No connection to the server. Your message is kept: try sending it again.'),
        'reset_confirm': _('Start a new conversation? The current one will be cleared.'),
        'greeting': _('Hi! What would you like to ask today?'),
        'reviewing': _('Looking at your jump now — I will come back with the answer. You can close the chat: '
                       'the answer will wait for you here.'),
        'stage_analysis': _('Reading the analysis results…'),
        'stage_frames': _('Looking at the key frames of the jump…'),
        'stage_writing': _('Writing the feedback…'),
        'review_prompt': _('Review this jump and give me feedback: what went well, what to fix first and '
                           'how to jump it better.'),
    }}


def auth(request):
    """Кнопка «Войти через Google» — только когда заданы оба ключа OAuth (settings);
    ссылки «Регистрация» — только когда регистрация открыта."""
    from django.conf import settings
    return {'google_oauth_enabled': getattr(settings, 'GOOGLE_OAUTH_ENABLED', False),
            'signup_open': getattr(settings, 'ACCOUNT_PASSWORD_SIGNUP_OPEN', True)}
