"""Признаки из ключевых точек: уровень льда, высоты, наклон оси, вращение, углы суставов.

Координаты: y в кадре направлен вниз. Все расстояния делятся на `scale` — «рост в кадре»
(медиана расстояния середина плеч → середина лодыжек), поэтому пороги не зависят от зума.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .base import (
    L_ANKLE, L_FOOT, L_HEEL, L_HIP, L_KNEE, L_SHOULDER, L_WRIST,
    R_ANKLE, R_FOOT, R_HEEL, R_HIP, R_KNEE, R_SHOULDER, R_WRIST,
    PoseSequence,
)


def interp_nan(a: np.ndarray) -> np.ndarray:
    """Линейно заполняет NaN по оси 0 (каждый столбец отдельно)."""
    a = np.array(a, dtype=float, copy=True)
    flat = a.reshape(a.shape[0], -1)
    idx = np.arange(a.shape[0])
    for c in range(flat.shape[1]):
        col = flat[:, c]
        ok = np.isfinite(col)
        if ok.sum() >= 2:
            col[~ok] = np.interp(idx[~ok], idx[ok], col[ok])
        elif ok.sum() == 1:
            col[~ok] = col[ok][0]
    return a


def smooth(x: np.ndarray, win: int) -> np.ndarray:
    """Скользящее среднее по оси 0 с отражением краёв."""
    if win <= 1:
        return x
    win = int(win) | 1
    pad = win // 2
    xp = np.pad(x, [(pad, pad)] + [(0, 0)] * (x.ndim - 1), mode='edge')
    kernel = np.ones(win) / win
    if x.ndim == 1:
        return np.convolve(xp, kernel, mode='valid')
    return np.stack([np.convolve(xp[:, i], kernel, mode='valid') for i in range(x.shape[1])], axis=1)


def rolling_percentile(x: np.ndarray, win: int, q: float) -> np.ndarray:
    """Скользящий перцентиль по оси 0 (устойчивее max к выбросам модели)."""
    pad = win // 2
    xp = np.pad(x, [(pad, pad)] + [(0, 0)] * (x.ndim - 1), mode='edge')
    view = np.lib.stride_tricks.sliding_window_view(xp, 2 * pad + 1, axis=0)
    return np.percentile(view, q, axis=-1)


def joint_angle(a: np.ndarray, b: np.ndarray, c: np.ndarray) -> np.ndarray:
    """Угол abc в градусах (в вершине b) для массивов (N, 2)."""
    v1, v2 = a - b, c - b
    cos = (v1 * v2).sum(-1) / (np.linalg.norm(v1, axis=-1) * np.linalg.norm(v2, axis=-1) + 1e-9)
    return np.degrees(np.arccos(np.clip(cos, -1, 1)))


def segments(mask: np.ndarray) -> list[tuple[int, int]]:
    """Непрерывные участки True: список (start, end_exclusive)."""
    m = np.concatenate([[False], mask.astype(bool), [False]])
    d = np.diff(m.astype(int))
    return list(zip(np.flatnonzero(d == 1), np.flatnonzero(d == -1)))


@dataclass
class Features:
    t: np.ndarray                  # реальное время кадра, с
    dt: float                      # шаг реального времени
    scale: float                   # «рост в кадре», px
    visible: np.ndarray            # кадр с найденным человеком
    foot_elev: np.ndarray          # (N, 2): высота стоп над локальным «полом» [L, R], доли роста
    hip_elev: np.ndarray           # высота таза над льдом
    wrist_elev: np.ndarray         # (N, 2) [L, R]
    tilt: np.ndarray               # наклон оси корпуса от вертикали, градусы
    rotation: np.ndarray           # накопленный угол линии плеч/таза, градусы (unwrap)
    rotation_jumps: np.ndarray     # |Δугла| между кадрами — для оценки надёжности
    knee: np.ndarray               # (N, 2) угол в колене [L, R]
    arm_width: np.ndarray          # среднее расстояние запястий до оси корпуса, доли роста
    free_leg: np.ndarray           # (N, 2) отведение ноги от вертикали (угол бедро→лодыжка)
    wrists_above_head: np.ndarray  # обе руки выше головы
    ankle_x: np.ndarray            # (N, 2) горизонталь лодыжек [L, R] с учётом камеры, доли роста
    hip_x: np.ndarray              # горизонталь таза с учётом камеры, доли роста
    facing_x: np.ndarray           # куда смотрит грудь по горизонтали кадра: +1 вправо, −1 влево
    facing_deg: np.ndarray         # ориентация к камере: 0 — лицом, ±180 — спиной, +90 — смотрит вправо
    orientation: np.ndarray        # 'front' | 'back' | 'right' | 'left' (куда повёрнут профилем)
    vis: np.ndarray                # (N, 33) видимость точек MediaPipe (0 — не найдена)
    sh_x: np.ndarray               # горизонталь середины плеч с учётом камеры, доли роста
    source_fps: float              # fps исходного видео (кадры в отчёте — его номера)

    def source_frame(self, i: int) -> int:
        """Номер кадра исходного (не замедленного) видео для кадра i анализа."""
        return int(round(float(self.t[min(max(i, 0), len(self.t) - 1)]) * self.source_fps))

    def far_side(self, i: int) -> str | None:
        """Сторона тела, закрытая корпусом (в профиль), иначе None."""
        o = self.orientation[min(max(i, 0), len(self.orientation) - 1)]
        return {'right': 'L', 'left': 'R'}.get(o)

    def frames(self, seconds: float) -> int:
        return max(1, int(round(seconds / self.dt)))


def compute(pose: PoseSequence, ice_window_s: float = 1.5) -> Features:
    n = pose.n_frames
    dt = pose.real_dt
    kp = pose.keypoints
    visible = np.isfinite(kp[:, L_HIP, 0])
    # Оценка камеры по однотонному льду даёт редкие ложные скачки — гасим медианой (~0.1 с)
    camera = rolling_percentile(pose.camera.astype(float), max(3, int(0.1 / dt)), 50)
    world = interp_nan(kp[..., :2] + camera[:, None, :])  # (N, 33, 2), с компенсацией камеры
    img = interp_nan(kp[..., :3])                         # (N, 33, 3) — для углов/вращения
    sw = max(1, int(round(0.03 / dt)))                    # сглаживание ~30 мс реального времени
    world = smooth(world.reshape(n, -1), sw).reshape(n, -1, 2)
    img = smooth(img.reshape(n, -1), sw).reshape(n, -1, 3)

    def mid(arr, a, b):
        return (arr[:, a] + arr[:, b]) / 2

    sh, hp = mid(world, L_SHOULDER, R_SHOULDER), mid(world, L_HIP, R_HIP)
    ank = mid(world, L_ANKLE, R_ANKLE)
    scale = float(np.nanmedian(np.linalg.norm(sh - ank, axis=1))) or 1.0

    # Нижняя точка каждой стопы (лодыжка/пятка/носок)
    foot_y = np.stack([world[:, [L_ANKLE, L_HEEL, L_FOOT], 1].max(axis=1),
                       world[:, [R_ANKLE, R_HEEL, R_FOOT], 1].max(axis=1)], axis=1)
    ice = rolling_percentile(foot_y.max(axis=1), max(3, int(ice_window_s / dt)), 90)
    foot_elev = (ice[:, None] - foot_y) / scale
    # Перспектива (спортсмен едет к камере/от неё) сдвигает «лёд» в кадре. Локальный «пол» —
    # нижний перцентиль высоты опорной (нижней) стопы за ~2 с; все высоты считаем от него.
    ground = rolling_percentile(foot_elev.min(axis=1), max(3, int(2.0 / dt)), 10)
    foot_elev = foot_elev - ground[:, None]
    hip_elev = (ice - hp[:, 1]) / scale - ground
    wrist_elev = (ice[:, None] - world[:, [L_WRIST, R_WRIST], 1]) / scale - ground[:, None]

    axis = sh - hp                                        # вверх по корпусу (y < 0)
    tilt = np.degrees(np.arctan2(np.abs(axis[:, 0]), -axis[:, 1]))

    # Вращение: угол линии плеч и линии таза в плоскости (x, z), усреднённый по кругу
    def line_angle(a, b):
        d = img[:, b] - img[:, a]
        return np.arctan2(d[:, 2], d[:, 0])
    a_sh, a_hp = line_angle(L_SHOULDER, R_SHOULDER), line_angle(L_HIP, R_HIP)
    ang = np.arctan2(np.sin(a_sh) + np.sin(a_hp), np.cos(a_sh) + np.cos(a_hp))
    rotation = np.degrees(np.unwrap(ang))
    rotation_jumps = np.abs(np.diff(rotation, prepend=rotation[:1]))

    knee = np.stack([joint_angle(img[:, L_HIP, :2], img[:, L_KNEE, :2], img[:, L_ANKLE, :2]),
                     joint_angle(img[:, R_HIP, :2], img[:, R_KNEE, :2], img[:, R_ANKLE, :2])], axis=1)

    # Ширина рук: расстояние запястий до прямой оси корпуса
    ax_unit = axis / (np.linalg.norm(axis, axis=1, keepdims=True) + 1e-9)
    def dist_to_axis(p):
        v = p - hp
        return np.abs(v[:, 0] * ax_unit[:, 1] - v[:, 1] * ax_unit[:, 0])
    arm_width = (dist_to_axis(world[:, L_WRIST]) + dist_to_axis(world[:, R_WRIST])) / 2 / scale

    def leg_abduction(h, a):
        v = world[:, a] - world[:, h]
        return np.degrees(np.arctan2(np.abs(v[:, 0]), v[:, 1]))
    free_leg = np.stack([leg_abduction(L_HIP, L_ANKLE), leg_abduction(R_HIP, R_ANKLE)], axis=1)

    head_y = world[:, 0, 1]
    wrists_above_head = (world[:, L_WRIST, 1] < head_y) & (world[:, R_WRIST, 1] < head_y)

    # Направление «лицом»: нормаль к линии плеч в плоскости (x, z) — f = (dz, −dx), d = L − R.
    # Лицом вправо (+x) ⇒ правое плечо ближе к камере (z меньше) ⇒ z_L − z_R > 0.
    dsh = img[:, L_SHOULDER] - img[:, R_SHOULDER]
    facing_x = dsh[:, 2] / (np.hypot(dsh[:, 0], dsh[:, 2]) + 1e-9)

    # Ориентация к камере: φ = atan2(dz, dx) для d = L − R (плечи); 0 — лицом к камере
    facing_deg = np.degrees(np.arctan2(dsh[:, 2], dsh[:, 0]))
    absf = np.abs(facing_deg)
    orientation = np.where(absf < 45, 'front', np.where(absf > 135, 'back',
                           np.where(facing_deg > 0, 'right', 'left')))
    vis = np.nan_to_num(kp[..., 3].astype(float), nan=0.0)

    return Features(
        t=np.arange(n) * dt, dt=dt, scale=scale, visible=visible,
        foot_elev=foot_elev, hip_elev=hip_elev, wrist_elev=wrist_elev, tilt=tilt,
        rotation=rotation, rotation_jumps=rotation_jumps, knee=knee, arm_width=arm_width,
        free_leg=free_leg, wrists_above_head=wrists_above_head,
        ankle_x=world[:, [L_ANKLE, R_ANKLE], 0] / scale, hip_x=hp[:, 0] / scale,
        facing_x=facing_x, facing_deg=facing_deg, orientation=orientation, vis=vis,
        sh_x=sh[:, 0] / scale, source_fps=float(pose.fps),
    )
