"""Плитки видео (сетка 4:5 в профиле) и «арсенал прыжков» — только из реальных данных.

Метка на плитке — как в айдентике Skivo: рамка показывает источник, цвет — результат.
Сейчас все оценки сделаны ИИ (проверки экспертом на сайте ещё нет), поэтому рамка у всех
меток пунктирная, со знаком «?»; оранжевая заливка — недокрут (q, <, <<).
"""
from __future__ import annotations

from django.utils.translation import gettext as _

from analyzer.attempts import jump_code
from analyzer.models import JumpReport, Video
from analyzer.services.scoring import BASE_VALUES

from .stats import NOT_A_JUMP

UNDER_MARKS = ('<<', '<', 'q')
# дуги-«следы прыжка» на фоне плитки (как в макете)
TRACES = ['M10 100 C 30 70, 60 40, 90 30', 'M5 90 C 40 110, 70 60, 95 50',
          'M15 105 C 35 60, 65 75, 92 35', 'M8 80 C 40 90, 55 45, 90 60']


def _report(video):
    try:
        return video.report
    except JumpReport.DoesNotExist:
        return None


def video_tiles(videos) -> list[dict]:
    tiles = []
    for i, v in enumerate(videos):
        r = _report(v)
        if v.status in Video.IN_PROGRESS:
            chip, kind, state = '…', 'wait', _('analysis in progress')
        elif v.status == Video.Status.FAILED:
            chip, kind, state = '!', 'fail', _('analysis failed')
        elif r is None or r.verdict in NOT_A_JUMP or not jump_code(v, r):
            chip, kind, state = '—', 'wait', _('no jump recognised')
        else:
            code = jump_code(v, r)
            mark = next((m for m in UNDER_MARKS if m in (r.info_marks or '')), '')
            chip = f'{code}{mark}?'
            kind = 'under' if mark else 'ai'
            state = _('AI answer, not checked by an expert')
        tiles.append({
            'video': v, 'chip': chip, 'kind': kind, 'trace': TRACES[i % len(TRACES)],
            'private': v.visibility == Video.Visibility.PRIVATE,
            'followers_only': v.visibility == Video.Visibility.FOLLOWERS,
            'aria': _('Video: %(title)s, %(chip)s, %(state)s') % {
                'title': v.title, 'chip': chip.rstrip('?'), 'state': state},
        })
    return tiles


def arsenal(per_jump: list[dict], learning: list[str]) -> list[dict]:
    """Прыжки с чистыми попытками (✓) и те, что спортсмен учит (…), в порядке таблицы ISU."""
    clean = {j['code'] for j in per_jump if j.get('clean')}
    codes = [c for c in BASE_VALUES if c in clean or c in learning]
    out = []
    for code in codes:
        ok = code in clean
        out.append({'code': code, 'ok': ok,
                    'aria': (_('%(jump)s: clean attempts by AI analysis') if ok
                             else _('%(jump)s: learning')) % {'jump': code}})
    return out
