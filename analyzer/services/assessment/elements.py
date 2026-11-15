"""Поиск «непрыжковых» элементов: вращения, дорожки шагов / хореография, кораблик, бауэр.

Эти элементы НЕ оцениваются (правильно/неправильно) — в отчёт идут только интервалы
времени «с … по …». Пороги — в settings.ANALYZER (ELEMENT_*).
"""
from __future__ import annotations

import numpy as np

from .features import Features, segments, smooth

DEFAULTS = {
    'ELEMENT_SPIN_MIN_RPS': 1.2,          # быстрее — вращение
    'ELEMENT_SPIN_MIN_S': 1.0,
    'ELEMENT_SPREAD_MIN_SEPARATION': 0.45,  # расстояние между стопами, доли роста
    'ELEMENT_SPREAD_MIN_S': 0.8,
    'ELEMENT_BAUER_KNEE_DEG': 150.0,      # одно колено согнуто сильнее — бауэр, иначе кораблик
    'ELEMENT_STEPS_WINDOW_S': 3.0,
    'ELEMENT_STEPS_MIN_TURNS': 4,         # поворотов (смен направления) в окне
    'ELEMENT_STEPS_MIN_S': 3.0,
    'ELEMENT_MERGE_GAP_S': 0.3,
}


def _merge(segs: list[tuple[int, int]], gap: int) -> list[tuple[int, int]]:
    out: list[list[int]] = []
    for s, e in sorted(segs):
        if out and s - out[-1][1] <= gap:
            out[-1][1] = max(out[-1][1], e)
        else:
            out.append([s, e])
    return [(s, e) for s, e in out]


def _free(mask: np.ndarray, busy: np.ndarray) -> np.ndarray:
    return mask & ~busy


def detect(f: Features, exclude: list[tuple[float, float]] | None = None,
           conf: dict | None = None) -> list[dict]:
    """Список {'code', 'start', 'end'} в секундах реального времени, по времени."""
    c = {**DEFAULTS, **(conf or {})}
    n = len(f.t)
    busy = np.zeros(n, dtype=bool)
    for t0, t1 in exclude or []:
        busy[(f.t >= t0) & (f.t <= t1)] = True
    gap = f.frames(c['ELEMENT_MERGE_GAP_S'])
    found: list[dict] = []

    def add(code, segs, min_s):
        for s, e in _merge(segs, gap):
            if (e - s) * f.dt >= min_s:
                found.append({'code': code, 'start': round(float(f.t[s]), 2),
                              'end': round(float(f.t[min(e, n) - 1]), 2)})
                busy[s:e] = True

    on_ice = f.foot_elev.min(axis=1) < 0.15
    rps = np.abs(np.gradient(f.rotation, f.dt)) / 360
    rps = smooth(np.nan_to_num(rps), max(1, f.frames(0.3)))

    # 1) Вращение: быстрое вращение на льду
    spin = _free(on_ice & (rps > c['ELEMENT_SPIN_MIN_RPS']) & f.visible, busy)
    add('spin', segments(spin), c['ELEMENT_SPIN_MIN_S'])

    # 2) Кораблик / бауэр: обе стопы на льду, широко разведены, без вращения
    both_down = (f.foot_elev < 0.12).all(axis=1)
    sep = np.abs(f.ankle_x[:, 0] - f.ankle_x[:, 1])
    spread = _free(both_down & (sep > c['ELEMENT_SPREAD_MIN_SEPARATION']) & (rps < 0.5), busy)
    for s, e in _merge(segments(spread), gap):
        if (e - s) * f.dt < c['ELEMENT_SPREAD_MIN_S']:
            continue
        bent = float(np.nanmedian(f.knee[s:e].min(axis=1)))
        code = 'ina_bauer' if bent < c['ELEMENT_BAUER_KNEE_DEG'] else 'spread_eagle'
        add(code, [(s, e)], c['ELEMENT_SPREAD_MIN_S'])

    # 3) Дорожка шагов / хореография: частые повороты (смены направления вращения корпуса)
    win = f.frames(c['ELEMENT_STEPS_WINDOW_S'])
    if n > win:
        vel = smooth(np.nan_to_num(np.gradient(f.rotation, f.dt)), max(1, f.frames(0.15)))
        moving = np.abs(vel) > 90          # поворот быстрее 90°/с
        sign = np.sign(vel) * moving
        turns = np.zeros(n)
        last = 0
        for i in range(n):
            if sign[i] != 0 and sign[i] != last:
                turns[i] = 1
                last = sign[i]
        counts = np.convolve(turns, np.ones(win), mode='same')
        steps = _free((counts >= c['ELEMENT_STEPS_MIN_TURNS']) & on_ice & f.visible, busy)
        add('step_sequence', segments(steps), c['ELEMENT_STEPS_MIN_S'])

    return sorted(found, key=lambda x: x['start'])
