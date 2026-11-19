"""Анатомическая чистка позы: корпус не может скручиваться «бантиком».

2D-модели позы иногда путают левую и правую сторону (особенно спиной к камере и на
быстром вращении). Тогда линии плеч и таза перекрещиваются, контур корпуса становится
«бантиком», а вращение считается неверно. Здесь для каждого кадра выбирается такая
разметка сторон, при которой:
  1) скрутка плеч относительно таза в пределах физически возможного (`MAX_TWIST_DEG`);
  2) контур корпуса (плечо—таз слева и справа) не перекрещивается в кадре;
  3) точки непрерывны во времени (ближе всего к предыдущему исправленному кадру).
Варианты: ничего не менять / поменять стороны всего тела / верха (голова, плечи, руки) /
низа (таз, ноги, стопы) / только ног / только стоп / только рук. Чистый numpy.
"""
from __future__ import annotations

from dataclasses import dataclass, replace

import numpy as np

from .base import PoseSequence

# Пары MediaPipe (левая, правая)
UPPER_PAIRS = [(1, 4), (2, 5), (3, 6), (7, 8), (9, 10), (11, 12), (13, 14), (15, 16),
               (17, 18), (19, 20), (21, 22)]
LOWER_PAIRS = [(23, 24), (25, 26), (27, 28), (29, 30), (31, 32)]
LEG_PAIRS = [(25, 26), (27, 28), (29, 30), (31, 32)]          # ноги без таза
FOOT_PAIRS = [(27, 28), (29, 30), (31, 32)]                    # только стопы
ARM_PAIRS = [(13, 14), (15, 16), (17, 18), (19, 20), (21, 22)]  # только руки
L_SH, R_SH, L_HIP, R_HIP = 11, 12, 23, 24
MAX_TWIST_DEG = 70.0


@dataclass
class CleanupReport:
    frames_fixed: int = 0
    twist_violations: int = 0
    bowties: int = 0


# Варианты путаницы сторон у 2D-модели: всё тело, верх, низ, только ноги/стопы/руки
SWAP_GROUPS = [UPPER_PAIRS, LOWER_PAIRS, UPPER_PAIRS + LOWER_PAIRS, LEG_PAIRS, FOOT_PAIRS,
               ARM_PAIRS]


def _swap(frame: np.ndarray, pairs) -> np.ndarray:
    out = frame.copy()
    for a, b in pairs:
        out[[a, b]] = out[[b, a]]
    return out


def _twist(frame: np.ndarray) -> float:
    def ang(a, b):
        d = frame[b, :3] - frame[a, :3]
        return np.degrees(np.arctan2(d[2], d[0]))
    return float((ang(L_SH, R_SH) - ang(L_HIP, R_HIP) + 180) % 360 - 180)


def _segments_cross(p1, p2, q1, q2) -> bool:
    def orient(a, b, c):
        return np.sign((b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0]))
    return (orient(p1, p2, q1) * orient(p1, p2, q2) < 0
            and orient(q1, q2, p1) * orient(q1, q2, p2) < 0)


def _frontal(frame: np.ndarray, a: int, b: int) -> bool:
    """Линия (плеч или таза) развёрнута к камере: ширина в кадре ≥ 60 % её длины в (x, z)."""
    d = frame[b, :3] - frame[a, :3]
    return abs(d[0]) >= 0.6 * float(np.hypot(d[0], d[2]))


def is_bowtie(frame: np.ndarray) -> bool:
    """Контур корпуса перекрещен: линия «левое плечо—левый таз» пересекает правую.

    Проверяется, только когда и плечи, и таз развёрнуты к камере (грудью или спиной):
    в профиль линии корпуса в 2D пересекаются и при правильной разметке.
    """
    if not (_frontal(frame, L_SH, R_SH) and _frontal(frame, L_HIP, R_HIP)):
        return False
    return _segments_cross(frame[L_SH, :2], frame[L_HIP, :2], frame[R_SH, :2], frame[R_HIP, :2])


def _cost(frame: np.ndarray, prev: np.ndarray | None, scale: float, max_twist: float) -> float:
    cost = 0.0
    tw = abs(_twist(frame))
    if tw > max_twist:
        cost += 10.0 + (tw - max_twist) / 10
    if is_bowtie(frame):
        cost += 5.0
    if prev is not None:
        idx = [i for pair in UPPER_PAIRS + LOWER_PAIRS for i in pair]
        d = np.linalg.norm(frame[idx, :2] - prev[idx, :2], axis=1)
        cost += float(np.nanmean(d)) / max(scale, 1e-6) * 4
    return cost


def fix_left_right(pose: PoseSequence, max_twist: float = MAX_TWIST_DEG) -> tuple[PoseSequence, CleanupReport]:
    kp = pose.keypoints.copy()
    rep = CleanupReport()
    valid = np.isfinite(kp[:, L_HIP, 0])
    if not valid.any():
        return pose, rep
    sh = (kp[valid][:, L_SH, :2] + kp[valid][:, R_SH, :2]) / 2
    ank = (kp[valid][:, 27, :2] + kp[valid][:, 28, :2]) / 2
    scale = float(np.nanmedian(np.linalg.norm(sh - ank, axis=1))) or 1.0
    prev = None
    for i in range(len(kp)):
        if not valid[i]:
            continue
        frame = kp[i]
        if abs(_twist(frame)) > max_twist:
            rep.twist_violations += 1
        if is_bowtie(frame):
            rep.bowties += 1
        candidates = [frame] + [_swap(frame, group) for group in SWAP_GROUPS]
        costs = [_cost(c, prev, scale, max_twist) for c in candidates]
        best = int(np.argmin(costs))
        # меняем разметку, только если это заметно лучше (иначе шум дёргал бы стороны):
        # либо большой абсолютный выигрыш (нарушена анатомия), либо кратный (непрерывность)
        gain = costs[0] - costs[best]
        if best != 0 and (gain > 0.5 or (gain > 0.15 and costs[best] < 0.4 * costs[0])):
            kp[i] = candidates[best]
            rep.frames_fixed += 1
        prev = kp[i]
    return replace(pose, keypoints=kp.astype(np.float32)), rep
