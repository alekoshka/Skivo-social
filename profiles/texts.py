"""Подписи профиля на языке запроса (из кодов statistics/achievements)."""
from django.utils.translation import gettext as _

from analyzer.services import scoring
from analyzer.services.assessment.knowledge import ERRORS


def jump_label(code: str) -> str:
    try:
        return scoring.jump_label(code)
    except (KeyError, ValueError, IndexError):
        return code


def error_title(code: str) -> str:
    spec = ERRORS.get(code)
    return str(spec.title) if spec else code


def achievement(a: dict) -> dict:
    """{'key', 'params'} → заголовок и пояснение."""
    p = dict(a.get('params') or {})
    code = p.get('code', '')
    p['jump'] = jump_label(code) if code else ''
    p.setdefault('n', '')
    titles = {
        'first_analysis': (_('First analysed jump'), _('The journey has started.')),
        'first_clean': (_('First clean jump'), _('%(jump)s counted without errors.')),
        'first_perfect': (_('First perfect jump'), _('%(jump)s performed perfectly.')),
        'first_double': (_('First clean double'), _('%(jump)s counted without errors.')),
        'first_triple': (_('First clean triple'), _('%(jump)s counted without errors.')),
        'first_quad': (_('First clean quad'), _('%(jump)s counted without errors.')),
        'first_axel': (_('First clean Axel'), _('%(jump)s counted without errors.')),
        'clean_streak': (_('Three clean jumps in a row'), _('Consistency is a skill too.')),
        'jumps_count': (_('%(n)s analysed jumps') % p, _('Every attempt is data for progress.')),
    }
    title, text = titles.get(a['key'], (a['key'], ''))
    icons = {'first_analysis': '🎬', 'first_clean': '✅', 'first_perfect': '🌟',
             'first_double': '2️⃣', 'first_triple': '3️⃣', 'first_quad': '4️⃣',
             'first_axel': '🅰️', 'clean_streak': '🔥', 'jumps_count': '🏅'}
    return {**a, 'title': title, 'text': text % p if '%(' in text else text,
            'icon': icons.get(a['key'], '⭐')}
