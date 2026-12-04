"""Геометрия SVG-графиков профиля (рисует шаблон, цвета — CSS-переменные темы).

Почему не Matplotlib (как графики отчёта): графики профиля интерактивные (подсказки при
наведении и касании), подстраиваются под ширину экрана и тёмную тему без перерисовки.
Правила оформления: один ряд — без легенды; линия 2 px, точки r ≥ 4 с кольцом цвета фона,
тонкая сетка, подписи — цветом текста, а не ряда; рядом всегда есть таблица с теми же числами.
"""
from __future__ import annotations

import math


def nice_ticks(vmax: float, count: int = 4) -> list[float]:
    """Круглые деления оси от 0 до ≥ vmax."""
    if vmax <= 0:
        return [0, 1]
    raw = vmax / count
    mag = 10 ** math.floor(math.log10(raw))
    step = next(m * mag for m in (1, 2, 2.5, 5, 10) if m * mag >= raw)
    n = math.ceil(vmax / step)
    return [round(i * step, 2) for i in range(n + 1)]


def line_chart(points: list[dict], width: int = 640, height: int = 220) -> dict | None:
    """points: [{'value', 'label', 'tip', 'href'}] по порядку. Меньше 2 точек — графика нет."""
    if len(points) < 2:
        return None
    left, right, top, bottom = 44, 16, 14, 30
    ticks = nice_ticks(max(p['value'] for p in points))
    ymax = ticks[-1] or 1
    plot_w, plot_h = width - left - right, height - top - bottom
    step = plot_w / (len(points) - 1)

    def y(v):
        return round(top + plot_h * (1 - v / ymax), 1)

    dots = []
    for i, p in enumerate(points):
        dots.append({**p, 'x': round(left + i * step, 1), 'y': y(p['value'])})
    path = 'M' + ' L'.join(f"{d['x']},{d['y']}" for d in dots)
    area = f"{path} L{dots[-1]['x']},{top + plot_h} L{dots[0]['x']},{top + plot_h} Z"
    # подписи оси X: первая, последняя и не больше 4 промежуточных
    every = max(1, math.ceil(len(dots) / 6))
    xlabels = [d for i, d in enumerate(dots) if i % every == 0 or i == len(dots) - 1]
    if len(xlabels) >= 2 and xlabels[-1]['x'] - xlabels[-2]['x'] < 50:
        xlabels.pop(-2)
    best = max(dots, key=lambda d: d['value'])
    return {
        'width': width, 'height': height, 'left': left, 'right': width - right,
        'top': top, 'base': top + plot_h,
        'grid': [{'y': y(t), 'label': f'{t:g}'} for t in ticks],
        'path': path, 'area': area, 'dots': dots, 'xlabels': xlabels,
        'last': dots[-1], 'best': best, 'hit_w': max(12, round(step, 1)),
    }


def bar_chart(items: list[dict], width: int = 640, bar: int = 20, gap: int = 14,
              label_w: int = 0) -> dict | None:
    """Горизонтальные столбцы: items [{'label', 'value', 'tip'}]. Подписи — над столбцом."""
    if not items:
        return None
    vmax = max(i['value'] for i in items) or 1
    left, right, label_h = 0, 48, 18
    plot_w = width - left - right - label_w
    rows, y = [], 0
    for it in items:
        w = max(4, round(plot_w * it['value'] / vmax, 1))
        x0, by, r = left + label_w, y + label_h, min(4, w / 2)
        # конец столбца скруглён на 4 px, у основания — прямой угол
        d = (f'M{x0},{by} H{x0 + w - r} Q{x0 + w},{by} {x0 + w},{by + r} V{by + bar - r} '
             f'Q{x0 + w},{by + bar} {x0 + w - r},{by + bar} H{x0} Z')
        rows.append({**it, 'y': y, 'label_y': y + 13, 'bar_y': by, 'w': w, 'd': d,
                     'value_x': x0 + w + 8, 'value_y': by + bar / 2 + 5})
        y += label_h + bar + gap
    return {'width': width, 'height': y - gap + 2, 'rows': rows, 'bar': bar, 'x0': left + label_w}
