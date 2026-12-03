"""Данные профиля для общей шапки: аватар, тема, непрочитанные уведомления, доступ ИИ."""


def profile(request):
    user = getattr(request, 'user', None)
    if not (user and user.is_authenticated):
        return {'ui_theme': 'system'}
    from .ai_context import allowed
    from .social import unread_messages
    from .models import Notification, Profile
    p, _ = Profile.objects.get_or_create(user=user)
    return {
        'my_profile': p,
        'ui_theme': p.theme,
        'unread_notifications': Notification.objects.filter(user=user, read_at__isnull=True).count(),
        'assistant_profile_allowed': allowed(p),
        'unread_messages': unread_messages(user),
    }
