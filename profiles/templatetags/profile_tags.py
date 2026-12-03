from django import template

register = template.Library()


@register.filter
def get_item(mapping, key):
    return mapping.get(key) if mapping else None


@register.filter
def other_party(link, user):
    """Второй участник связи «спортсмен ↔ тренер»."""
    return link.other(user)
