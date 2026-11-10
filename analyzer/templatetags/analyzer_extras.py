"""Фильтры шаблонов анализатора."""
from django import template
from django.utils.formats import number_format

from ..services import scoring

register = template.Library()


@register.filter
def mmss(seconds):
    """3.2 → «00:03.20» (секунды исходного видео; разделитель — по языку)."""
    if seconds is None or seconds == '':
        return ''
    s = max(0.0, float(seconds))
    minutes, rest = divmod(s, 60)
    return '%02d:%s' % (minutes, number_format(rest, 2).zfill(5))


@register.filter
def evaluated_ok(items):
    """Оценённые параметры без замечаний."""
    return [o for o in items if o['state'] == 'evaluated' and not o['flagged']]


@register.filter
def jump_label(code):
    return scoring.jump_label(code) if code in scoring.BASE_VALUES else code


@register.filter
def not_evaluated(items):
    return [o for o in items if o['state'] == 'not_evaluated']
