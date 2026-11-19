"""Скелет из 30 точек (+ 4 точки стоп) поверх 33 точек MediaPipe — схема «вариант А».

  голова 4   — макушка*, нос, левое и правое ухо
  шея 4      — верх шеи*, основание шеи*, левый и правый бок шеи*
  плечи 2    — левое, правое
  пояс 2     — левый*, правый* (на 60 % пути от плеча к тазу)
  таз 2      — левый, правый тазобедренный сустав
  бёдра 4    — середина бедра* и колено, слева и справа
  голени 4   — середина голени* и лодыжка, слева и справа
  руки 8     — локоть, запястье, большой и указательный пальцы, слева и справа
  стопы 4    — пятка и носок, слева и справа (нужны для приземления, зубца и выезда)
* — вычисляемые точки (у MediaPipe их нет): строятся из соседних; их видимость = минимум
  видимости исходных точек.

Чистый numpy, без Django.
"""
from __future__ import annotations

import numpy as np

# MediaPipe
_NOSE, _L_EAR, _R_EAR = 0, 7, 8
_L_SH, _R_SH, _L_EL, _R_EL, _L_WR, _R_WR = 11, 12, 13, 14, 15, 16
_L_IDX, _R_IDX, _L_THUMB, _R_THUMB = 19, 20, 21, 22
_L_HIP, _R_HIP, _L_KNEE, _R_KNEE, _L_ANK, _R_ANK = 23, 24, 25, 26, 27, 28
_L_HEEL, _R_HEEL, _L_TOE, _R_TOE = 29, 30, 31, 32

# (имя, сторона, способ получения)
POINTS: list[tuple[str, str]] = [
    ('crown', 'C'), ('nose', 'C'), ('ear_l', 'L'), ('ear_r', 'R'),                    # голова
    ('neck_top', 'C'), ('neck_base', 'C'), ('neck_l', 'L'), ('neck_r', 'R'),          # шея
    ('shoulder_l', 'L'), ('shoulder_r', 'R'),                                         # плечи
    ('waist_l', 'L'), ('waist_r', 'R'),                                               # пояс
    ('hip_l', 'L'), ('hip_r', 'R'),                                                   # таз
    ('thigh_l', 'L'), ('knee_l', 'L'), ('thigh_r', 'R'), ('knee_r', 'R'),             # бёдра
    ('shin_l', 'L'), ('ankle_l', 'L'), ('shin_r', 'R'), ('ankle_r', 'R'),             # голени
    ('elbow_l', 'L'), ('wrist_l', 'L'), ('thumb_l', 'L'), ('index_l', 'L'),           # руки
    ('elbow_r', 'R'), ('wrist_r', 'R'), ('thumb_r', 'R'), ('index_r', 'R'),
    ('heel_l', 'L'), ('toe_l', 'L'), ('heel_r', 'R'), ('toe_r', 'R'),                 # стопы
]
INDEX = {name: i for i, (name, _) in enumerate(POINTS)}
NUM_POINTS = len(POINTS)   # 34 = 30 по схеме + 4 точки стоп
DERIVED = {'crown', 'neck_top', 'neck_base', 'neck_l', 'neck_r',
           'waist_l', 'waist_r', 'thigh_l', 'thigh_r', 'shin_l', 'shin_r'}

_DIRECT = {
    'nose': _NOSE, 'ear_l': _L_EAR, 'ear_r': _R_EAR,
    'shoulder_l': _L_SH, 'shoulder_r': _R_SH, 'hip_l': _L_HIP, 'hip_r': _R_HIP,
    'knee_l': _L_KNEE, 'knee_r': _R_KNEE, 'ankle_l': _L_ANK, 'ankle_r': _R_ANK,
    'elbow_l': _L_EL, 'elbow_r': _R_EL, 'wrist_l': _L_WR, 'wrist_r': _R_WR,
    'thumb_l': _L_THUMB, 'thumb_r': _R_THUMB, 'index_l': _L_IDX, 'index_r': _R_IDX,
    'heel_l': _L_HEEL, 'heel_r': _R_HEEL, 'toe_l': _L_TOE, 'toe_r': _R_TOE,
}


def _c(*names: str) -> list[tuple[int, int]]:
    return [(INDEX[a], INDEX[b]) for a, b in zip(names, names[1:])]


# Кости: (a, b, сторона) — сторона для цвета: L синяя, R оранжевая, C белая
BONES: list[tuple[int, int, str]] = [
    *[(a, b, 'C') for a, b in _c('crown', 'neck_top', 'neck_base')],
    (INDEX['nose'], INDEX['neck_top'], 'C'),
    (INDEX['ear_l'], INDEX['crown'], 'L'), (INDEX['ear_r'], INDEX['crown'], 'R'),
    (INDEX['ear_l'], INDEX['neck_top'], 'L'), (INDEX['ear_r'], INDEX['neck_top'], 'R'),
    (INDEX['neck_l'], INDEX['neck_base'], 'L'), (INDEX['neck_r'], INDEX['neck_base'], 'R'),
    (INDEX['neck_l'], INDEX['shoulder_l'], 'L'), (INDEX['neck_r'], INDEX['shoulder_r'], 'R'),
    (INDEX['shoulder_l'], INDEX['shoulder_r'], 'C'),
    *[(a, b, 'L') for a, b in _c('shoulder_l', 'waist_l', 'hip_l', 'thigh_l', 'knee_l',
                                  'shin_l', 'ankle_l', 'heel_l', 'toe_l', 'ankle_l')],
    *[(a, b, 'R') for a, b in _c('shoulder_r', 'waist_r', 'hip_r', 'thigh_r', 'knee_r',
                                  'shin_r', 'ankle_r', 'heel_r', 'toe_r', 'ankle_r')],
    (INDEX['waist_l'], INDEX['waist_r'], 'C'), (INDEX['hip_l'], INDEX['hip_r'], 'C'),
    *[(a, b, 'L') for a, b in _c('shoulder_l', 'elbow_l', 'wrist_l', 'index_l')],
    (INDEX['wrist_l'], INDEX['thumb_l'], 'L'),
    *[(a, b, 'R') for a, b in _c('shoulder_r', 'elbow_r', 'wrist_r', 'index_r')],
    (INDEX['wrist_r'], INDEX['thumb_r'], 'R'),
]
SIDES = [side for _, side in POINTS]


def build(keypoints: np.ndarray) -> np.ndarray:
    """(N, 33, 4) MediaPipe → (N, 34, 4): x, y, z, visibility по схеме «вариант А»."""
    kp = np.asarray(keypoints, dtype=float)
    out = np.full((kp.shape[0], NUM_POINTS, 4), np.nan)
    for name, src in _DIRECT.items():
        out[:, INDEX[name]] = kp[:, src]

    def p(i):
        return kp[:, i, :3]

    def vis(*idx):
        return np.min(np.stack([kp[:, i, 3] for i in idx], axis=1), axis=1)

    def put(name, xyz, v):
        out[:, INDEX[name], :3] = xyz
        out[:, INDEX[name], 3] = v

    ears = (p(_L_EAR) + p(_R_EAR)) / 2
    shoulders = (p(_L_SH) + p(_R_SH)) / 2
    head_up = ears - shoulders                       # вектор от плеч к голове
    v_head = vis(_L_EAR, _R_EAR, _L_SH, _R_SH)
    put('crown', ears + 0.45 * head_up, v_head)
    neck_base = shoulders + 0.12 * head_up
    put('neck_base', neck_base, vis(_L_SH, _R_SH))
    put('neck_top', ears - 0.35 * head_up, v_head)
    half = 0.18 * (p(_L_SH) - p(_R_SH))              # бока шеи: к своим плечам
    put('neck_l', neck_base + half, vis(_L_SH, _R_SH))
    put('neck_r', neck_base - half, vis(_L_SH, _R_SH))
    for s, sh, hip, knee, ank in (('l', _L_SH, _L_HIP, _L_KNEE, _L_ANK),
                                  ('r', _R_SH, _R_HIP, _R_KNEE, _R_ANK)):
        put(f'waist_{s}', p(sh) + 0.6 * (p(hip) - p(sh)), vis(sh, hip))
        put(f'thigh_{s}', (p(hip) + p(knee)) / 2, vis(hip, knee))
        put(f'shin_{s}', (p(knee) + p(ank)) / 2, vis(knee, ank))
    return out
