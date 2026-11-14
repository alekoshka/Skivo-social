"""Распознавание типа прыжка по заходу и толчку (часть модели №2).

Правила (для вращения против часовой стрелки; для «по часовой» стороны зеркальны):

  Рёберные — толчок ребром конька опорной ноги, без зубца:
    Сальхов    — заход спиной, с дуги назад-внутрь на ЛЕВОЙ ноге, свободная (правая) делает мах;
    Риттбергер — заход спиной со скрещёнными ногами, толчок ПРАВОЙ ногой;
    Аксель     — единственный с заходом ЛИЦОМ вперёд (поэтому на ½ оборота больше).
  Зубцовые — толчок зубцом свободной ноги, которая перед отрывом ставится на лёд сзади:
    Тулуп — едет на правой, зубец ЛЕВОЙ ноги;
    Флип  — едет на левой (внутреннее ребро), зубец ПРАВОЙ; заход С РАЗВОРОТА (тройка/моухок);
    Лутц  — едет на левой (наружное ребро), зубец ПРАВОЙ; длинный заход спиной БЕЗ разворота.

Признаки по 2D-позе:
  forward   — грудь развёрнута по направлению движения перед толчком → аксель;
  toe_pick  — перед отрывом обе стопы на льду и широко разведены (зубец поставлен сзади);
  skating   — какая нога была опорной на заходе (ниже над льдом), free — вторая;
  turn      — поворот корпуса ≥ RECOGNITION_TURN_DEG за ~1 с до толчка (разворот у флипа).
Ребро (внутреннее/наружное) в 2D почти не видно, поэтому флип/лутц различаются по заходу
и получают пониженную уверенность.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from .base import Note
from .features import Features

KINDS = ('T', 'S', 'Lo', 'F', 'Lz', 'A')


@dataclass
class Recognition:
    kind: str
    confidence: float
    evidence: list[Note] = field(default_factory=list)
    metrics: dict = field(default_factory=dict)


def recognize(f: Features, a: int, rotation_direction: str, conf: dict | None = None) -> Recognition:
    """a — кадр отрыва. Возвращает тип прыжка (без числа оборотов) и доказательства."""
    c = {'RECOGNITION_FORWARD': 0.35, 'RECOGNITION_TOE_SEPARATION': 0.25,
         'RECOGNITION_TURN_DEG': 100.0, **(conf or {})}
    ccw = rotation_direction != 'cw'
    near, far = (0, 1) if ccw else (1, 0)   # для ccw: near = левая, far = правая
    side_note = {0: 'left', 1: 'right'}
    m: dict = {}
    ev: list[Note] = []

    def window(t0: float, t1: float) -> slice:
        return slice(max(0, a - f.frames(t0)), max(1, a - f.frames(t1)))

    # --- заход лицом или спиной (относительно направления движения) ----------------
    # Направление движения — по длинному отрезку захода: в последние ~0.25 с таз уходит
    # назад/вверх при постановке зубца («перепрыгивание» через зубец) и врёт о направлении.
    # Куда смотрит грудь — до начала предварительной докрутки на толчке.
    travel = window(1.2, 0.25)
    hx = f.hip_x[travel]
    vx = float((hx[-1] - hx[0]) / max(len(hx) * f.dt, 1e-6)) if len(hx) > 1 else 0.0
    facing_w = f.facing_x[window(0.7, 0.25)]
    face = float(np.nanmedian(facing_w)) if facing_w.size else 0.0
    moving = abs(vx) > 0.3                  # ≥ 0.3 роста в секунду
    forward = face * np.sign(vx) if moving else 0.0
    m.update(entry_speed=round(vx, 2), entry_facing=round(face, 2), forwardness=round(forward, 2))

    # --- опорная нога захода и свободная -------------------------------------------
    glide = window(0.8, 0.1)
    elev = np.nanmean(f.foot_elev[glide], axis=0) if f.foot_elev[glide].size else np.zeros(2)
    skating = int(np.argmin(elev))
    free = 1 - skating
    foot_conf = float(np.clip(abs(elev[0] - elev[1]) / 0.1, 0, 1))
    m.update(skating_foot='LR'[skating], foot_confidence=round(foot_conf, 2))

    # --- зубец: обе стопы на льду и разведены перед отрывом ------------------------
    w = window(0.35, 0.0)
    fe = f.foot_elev[w]
    low = fe.min(axis=1, keepdims=True)
    both_down = ((fe - low) < 0.06).all(axis=1) & (fe < 0.15).all(axis=1)
    sep = np.abs(f.ankle_x[w, 0] - f.ankle_x[w, 1])
    pick = both_down & (sep > c['RECOGNITION_TOE_SEPARATION'])
    toe_strength = float(np.clip(pick.sum() * f.dt / 0.06, 0, 1))
    m.update(toe_pick=round(toe_strength, 2), foot_separation=round(float(sep.max()) if sep.size else 0, 2))

    # --- разворот на заходе (флип) -------------------------------------------------
    turn_w = window(1.3, 0.35)
    rot = f.rotation[turn_w]
    turn = float(np.nanmax(rot) - np.nanmin(rot)) if rot.size else 0.0
    m['entry_turn_deg'] = round(turn, 0)

    if forward > c['RECOGNITION_FORWARD']:
        ev.append(Note('rec_forward'))
        return Recognition('A', round(min(0.9, 0.5 + forward / 2), 2), ev, m)

    if toe_strength >= 0.5:
        ev.append(Note(f'rec_toe_pick_{side_note[free]}'))
        if free == near:   # для ccw: зубец левой → тулуп
            return Recognition('T', round(0.5 + 0.35 * foot_conf, 2), ev, m)
        ev.append(Note('rec_edge_unclear'))
        if turn >= c['RECOGNITION_TURN_DEG']:
            ev.append(Note('rec_turn_entry', {'deg': round(turn)}))
            return Recognition('F', round(min(0.7, 0.45 + 0.25 * foot_conf), 2), ev, m)
        ev.append(Note('rec_no_turn_entry'))
        return Recognition('Lz', round(min(0.7, 0.45 + 0.25 * foot_conf), 2), ev, m)

    ev.append(Note(f'rec_edge_{side_note[skating]}'))
    if skating == near:    # для ccw: толчок с левой → сальхов
        return Recognition('S', round(0.45 + 0.35 * foot_conf, 2), ev, m)
    return Recognition('Lo', round(0.45 + 0.35 * foot_conf, 2), ev, m)


def intended_revolutions(kind: str, rotation_deg: float) -> int:
    """Число оборотов по измеренному вращению (если прыжок не заявлен).

    В окно «полёта» попадает часть вращения на зубце/ребре при толчке и на выезде, поэтому
    чистый прыжок обычно показывает +0.3…0.6 оборота сверх номинала. Попыткой большего
    прыжка считаем только недокрут ≤ ¼ оборота (n − 0.25 и выше); всё, что меньше, —
    прыжок с меньшим числом оборотов (без заявки «<» и «<<» неотличимы от чистого меньшего).
    """
    x = rotation_deg / 360 - (0.5 if kind == 'A' else 0.0)
    return int(np.clip(np.floor(x + 0.25), 1, 4))


def revolutions_from_air(kind: str, air_time_s: float) -> int:
    """Грубая оценка по времени полёта (если вращение не измерено): ~0.1 с + 0.16 с/оборот."""
    x = (air_time_s - 0.10) / 0.16 - (0.5 if kind == 'A' else 0.0)
    return int(np.clip(round(x), 1, 4))
