"""Покадровый разбор прыжка по фазам (методика заказчика).

Порядок: заход → толчок → полёт и группировка → приземление → выезд.
Все моменты — в НОМЕРАХ КАДРОВ ИСХОДНОГО видео (а не замедленного), время полёта =
(кадр касания − первый кадр полёта) / fps исходника. Если нужная точка закрыта телом или
не видна, измерение = None, а в `undetermined` пишется причина:
  'occluded'   — нога/рука закрыта корпусом или не найдена моделью;
  'pose_only'  — по позе это не измерить (ребро конька: лезвие должно быть видно в кадре);
  'projection' — в 2D-проекции не определить (дуга захода).
Чистый numpy.
"""
from __future__ import annotations

import numpy as np

from .base import (L_ANKLE, L_FOOT, L_HEEL, L_HIP, L_KNEE, L_WRIST, R_ANKLE, R_FOOT, R_HEEL,
                   R_HIP, R_KNEE, R_WRIST)
from .features import Features

VIS_MIN = 0.5           # ниже — точка считается ненайденной
FAR_SIDE_VIS_MIN = 0.75  # в профиль дальняя (закрытая корпусом) сторона требует большей уверенности
LEG = {0: (L_HIP, L_KNEE, L_ANKLE, L_HEEL, L_FOOT), 1: (R_HIP, R_KNEE, R_ANKLE, R_HEEL, R_FOOT)}

# Рёбра толчка по виду прыжка (методика): направление, ребро, зубец
TAKEOFF_EDGE = {
    'A': ('forward', 'outside', False), 'S': ('back', 'inside', False),
    'Lo': ('back', 'outside', False), 'T': ('back', 'outside', True),
    'F': ('back', 'inside', True), 'Lz': ('back', 'outside', True),
}
COMPACT_ARMS = 0.15     # руки у оси корпуса, доли роста
COMPACT_LEGS = 0.15     # лодыжки рядом (ноги собраны), доли роста


def _visible(f: Features, joints, sl: slice, side: str | None = None) -> bool:
    v = f.vis[sl][:, list(joints)]
    if v.size == 0 or float(v.mean()) < VIS_MIN:
        return False
    if side is not None:
        mid = (sl.start + sl.stop) // 2
        if f.far_side(mid) == side and float(v.mean()) < FAR_SIDE_VIS_MIN:
            return False
    return True


def _r(x, nd=2):
    return None if x is None or not np.isfinite(x) else round(float(x), nd)


def analyse(f: Features, a: int, b: int, end: int, kind: str, skating: int,
            support: int, deficit_deg: float | None) -> dict:
    """a — кадр отрыва, b — конец полёта (b−1 — касание), end — конец окна выезда.
    skating — опорная нога захода (0 L / 1 R), support — нога приземления."""
    und: dict[str, str] = {}
    out: dict[str, dict] = {'entry': {}, 'takeoff': {}, 'flight': {}, 'landing': {}, 'exit': {}}
    src = f.source_frame
    land = b - 1
    free = 1 - skating

    def win(t0: float, t1: float, at: int = a) -> slice:
        return slice(max(0, at - f.frames(t0)), max(1, min(len(f.t), at - f.frames(t1) + 1)))

    def side(i):
        return 'LR'[i]

    # ------------------------------------------------------------------ заход
    e = out['entry']
    travel = win(1.2, 0.25)
    hx = f.hip_x[travel]
    e['speed'] = _r(abs(hx[-1] - hx[0]) / max(len(hx) * f.dt, 1e-6)) if len(hx) > 1 else None
    und['entry.arc'] = 'projection'
    squat = win(1.0, 0.0)
    if _visible(f, LEG[skating][:3], squat, side(skating)):
        knee = f.knee[squat, skating]
        i_min = int(np.nanargmin(knee))
        k_min = float(knee[i_min])
        e['knee_min_deg'] = _r(k_min, 0)
        e['knee_min_frame'] = src(squat.start + i_min)
        deep = np.flatnonzero(knee <= k_min + 10)
        e['squat_s'] = _r(len(deep) * f.dt)
        e['extension_start_frame'] = src(squat.start + int(deep[-1]))   # последний кадр «внизу»
        e['knee_takeoff_deg'] = _r(f.knee[a, skating], 0)
        e['extended_at_takeoff'] = bool(f.knee[a, skating] >= 155)
        # корпус и таз относительно опорного конька (+ — по ходу движения)
        direction = np.sign(hx[-1] - hx[0]) if len(hx) > 1 and hx[-1] != hx[0] else 1.0
        i = squat.start + i_min
        e['pelvis_offset'] = _r((f.hip_x[i] - f.ankle_x[i, skating]) * direction)
        e['torso_offset'] = _r((f.sh_x[i] - f.ankle_x[i, skating]) * direction)
    else:
        for k in ('knee_min_deg', 'squat_s', 'knee_takeoff_deg', 'pelvis_offset', 'torso_offset'):
            und[f'entry.{k}'] = 'occluded'

    # ------------------------------------------------------------------ толчок
    t = out['takeoff']
    direction_, edge, toe = TAKEOFF_EDGE.get(kind, ('back', None, False))
    t['expected_edge'] = f'{direction_}_{edge}' if edge else None
    t['toe_assist'] = toe
    und['takeoff.edge'] = 'pose_only'
    t['tilt_deg'] = _r(f.tilt[a], 0)
    near = win(0.5, -0.15)
    rel = np.arange(near.start, near.stop) - a           # кадры анализа относительно отрыва

    def rel_src(i_rel):
        return int(round(i_rel * f.dt * f.source_fps))

    if 'knee_min_frame' in e:
        t['extension_start_rel'] = e['extension_start_frame'] - src(a)
    if _visible(f, LEG[free][2:3], near, side(free)):
        # мах свободной ногой — пик скорости её лодыжки
        sp = np.abs(np.gradient(f.ankle_x[near, free]))
        t['free_leg_swing_rel'] = rel_src(int(rel[int(np.argmax(sp))]))
    else:
        und['takeoff.free_leg_swing_rel'] = 'occluded'
    if _visible(f, (L_WRIST, R_WRIST), near):
        up = np.gradient(f.wrist_elev[near].mean(axis=1))      # скорость подъёма рук
        t['arms_swing_rel'] = rel_src(int(rel[int(np.argmax(up))]))
    else:
        und['takeoff.arms_swing_rel'] = 'occluded'
    rps = np.abs(np.gradient(f.rotation[near], f.dt)) / 360
    turning = np.flatnonzero(rps > 1.0)
    t['rotation_onset_rel'] = rel_src(int(rel[turning[0]])) if len(turning) else None
    if toe:
        w = win(0.35, 0.0)
        fe = f.foot_elev[w]
        both = ((fe - fe.min(axis=1, keepdims=True)) < 0.06).all(axis=1) & (fe < 0.15).all(axis=1)
        sep = np.abs(f.ankle_x[w, 0] - f.ankle_x[w, 1])
        hit = np.flatnonzero(both & (sep > 0.25))
        if len(hit):
            t['toe_touch_rel'] = src(w.start + int(hit[0])) - src(a)
            t['toe_distance'] = _r(sep[hit[0]])
        else:
            und['takeoff.toe_touch_rel'] = 'occluded'

    # ------------------------------------------------------------------ полёт
    fl = out['flight']
    fl['first_air_frame'] = src(a)
    fl['contact_frame'] = src(land)
    fl['air_frames'] = fl['contact_frame'] - fl['first_air_frame']
    fl['air_time_s'] = _r(fl['air_frames'] / f.source_fps, 3)
    air = slice(a, max(a + 1, land))
    legs_sep = np.abs(f.ankle_x[air, 0] - f.ankle_x[air, 1])
    compact = (f.arm_width[air] < COMPACT_ARMS) & (legs_sep < COMPACT_LEGS)
    if _visible(f, (L_WRIST, R_WRIST, L_ANKLE, R_ANKLE), air):
        idx = np.flatnonzero(compact)
        if len(idx):
            first, last = int(idx[0]), int(idx[-1])
            fl['tuck_frames'] = src(a + first) - src(a)
            fl['tuck_held'] = _r(compact[first:last + 1].mean())
            fl['open_frames_before_landing'] = src(land) - src(a + last)
        else:
            fl['tuck_frames'] = None
            fl['no_compact_position'] = True
    else:
        und['flight.tuck_frames'] = 'occluded'
    fl['tilt_first_frame_deg'] = _r(f.tilt[a], 0)
    fl['tilt_max_deg'] = _r(np.nanmax(f.tilt[air]), 0)
    onset = np.flatnonzero(f.tilt[air] > 15)
    if len(onset):
        i_on = a + int(onset[0])
        fl['tilt_onset_rel'] = src(i_on) - src(a)
        # что двигалось сильнее всего за ~0.1 с до появления наклона
        pre = slice(max(a, i_on - f.frames(0.1)), max(a + 1, i_on))
        moves = {
            'arms': float(np.nanmean(np.abs(np.gradient(f.arm_width[pre])))) if pre.stop - pre.start > 1 else 0,
            'legs': float(np.nanmean(np.abs(np.gradient(np.abs(f.ankle_x[pre, 0] - f.ankle_x[pre, 1])))))
            if pre.stop - pre.start > 1 else 0,
            'torso': float(np.nanmean(np.abs(np.gradient(f.tilt[pre])))) / 90 if pre.stop - pre.start > 1 else 0,
        }
        fl['tilt_preceded_by'] = max(moves, key=moves.get) if any(moves.values()) else None
        fl['tilt_origin'] = 'takeoff' if fl['tilt_onset_rel'] <= 0 else 'flight'

    # ------------------------------------------------------------------ приземление
    ld = out['landing']
    ld['contact_frame'] = src(land)
    ld['foot'] = 'LR'[support]
    und['landing.edge'] = 'pose_only'
    ld['deficit_deg'] = _r(deficit_deg, 0) if deficit_deg is not None else None
    after = slice(land, max(land + 1, min(end, land + f.frames(0.25))))
    if _visible(f, LEG[support][:3], after, side(support)):
        ld['knee_min_deg'] = _r(np.nanmin(f.knee[after, support]), 0)
        ld['torso_offset'] = _r(np.nanmean(f.sh_x[after] - f.ankle_x[after, support]))
    else:
        und['landing.knee_min_deg'] = 'occluded'
    turn = slice(land, max(land + 1, min(end, land + f.frames(0.3))))
    ld['rotation_after_contact_deg'] = _r(abs(f.rotation[turn.stop - 1] - f.rotation[land]), 0)
    # Задержки — ещё и в секундах: сравнение идёт по времени (кадры — только при равном FPS)
    for phase in ('takeoff', 'flight'):
        d = out[phase]
        for key in list(d):
            if d[key] is None or isinstance(d[key], bool):
                continue
            if key.endswith('_rel'):
                d[key[:-4] + '_s'] = _r(d[key] / f.source_fps, 3)
            elif key in ('tuck_frames', 'open_frames_before_landing'):
                name = {'tuck_frames': 'tuck_s', 'open_frames_before_landing': 'open_before_landing_s'}[key]
                d[name] = _r(d[key] / f.source_fps, 3)
    out['fps'] = f.source_fps
    out['undetermined'] = und
    return out
