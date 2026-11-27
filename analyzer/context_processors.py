from django.utils.translation import gettext as _


def assistant(request):
    """Строки для окна ИИ-помощника (assistant.js) — на языке страницы."""
    return {'assistant_i18n': {
        'with_analysis': _('Analysis results attached'),
        'network': _('No connection to the server. Your message is kept: try sending it again.'),
        'reset_confirm': _('Start a new conversation? The current one will be cleared.'),
        'greeting': _('Hi! What would you like to ask today?'),
    }}
