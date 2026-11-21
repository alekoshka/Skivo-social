"""Права на редактирование (отметки, заметки, отметка отрыва).

Сейчас в проекте нет входа: загружать, переобрабатывать и удалять видео может любой
посетитель. Поэтому по умолчанию (EDIT_REQUIRES_LOGIN = False) так же можно и размечать.
Если включить EDIT_REQUIRES_LOGIN, редактировать смогут только вошедшие пользователи
с правом analyzer.change_video (или персонал); заметку — также её автор.
"""
from django.conf import settings


def can_edit(request, note=None) -> bool:
    if not settings.ANALYZER.get('EDIT_REQUIRES_LOGIN', False):
        return True
    user = request.user
    if not user.is_authenticated:
        return False
    if note is not None and note.author_id == user.pk:
        return True
    return user.is_staff or user.has_perm('analyzer.change_video')
