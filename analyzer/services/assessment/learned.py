"""Обученное распознавание прыжка (часть модели №2), датасет SkatingVerse.

Нейросеть по последовательности скелета вокруг отрыва предсказывает:
  • вид прыжка — T, S, Lo, F, Lz, A или «не прыжок» (вращение/дорожка);
  • число оборотов — 1…4 (у акселя — 1A…3A, т.е. +½ оборота фактически).

Предобработка общая для обучения (training/) и сайта — функция `sequence()`:
скелет после исправления «бантика» (cleanup.fix_left_right) и признаки из features.compute,
окно [отрыв − PRE_S, отрыв + POST_S] (−0.4…+1.6 с), частота RATE Гц. Поэтому разная частота кадров
и замедление видео на вход не влияют.

Веса — ONNX (`ml_models/jump_classifier.onnx`, обучает training/train.py), запуск —
onnxruntime на CPU. Нет файла/onnxruntime → `available()` = False, работают правила
recognition.py. Модуль не знает о Django.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import numpy as np

from .base import PoseSequence
from .features import Features, interp_nan

KINDS7 = ('T', 'S', 'Lo', 'F', 'Lz', 'A', 'none')
RATE = 25.0          # Гц
# Окно −0.4…+1.6 с вокруг отрыва: толчок, полёт, приземление. Клипы SkatingVerse короткие
# (медиана 2.3 с, до отрыва 0.4–0.8 с) — длинного захода в данных нет, учиться на нём нельзя,
# а пустые края длинного окна сеть использовала как подсказку класса (v1).
PRE_S = 0.4          # толчок
POST_S = 1.6         # полёт и приземление
T_LEN = int(round((PRE_S + POST_S) * RATE))

# 19 точек MediaPipe: нос, уши, плечи, локти, запястья, таз, колени, лодыжки, пятки, носки
JOINTS = (0, 7, 8, 11, 12, 13, 14, 15, 16, 23, 24, 25, 26, 27, 28, 29, 30, 31, 32)
N_CH = len(JOINTS) * 2 + 12

# Пары левая/правая MediaPipe — для зеркального отражения (аугментация)
MIRROR = list(range(33))
for _l, _r in ((1, 4), (2, 5), (3, 6), (7, 8), (9, 10), (11, 12), (13, 14), (15, 16),
               (17, 18), (19, 20), (21, 22), (23, 24), (25, 26), (27, 28), (29, 30), (31, 32)):
    MIRROR[_l], MIRROR[_r] = _r, _l


def mirror_pose(pose: PoseSequence) -> PoseSequence:
    """Зеркальное видео: тот же прыжок с вращением в другую сторону (метка не меняется)."""
    kp = pose.keypoints[:, MIRROR].copy()
    kp[..., 0] = pose.width - kp[..., 0]   # глубина z при отражении кадра не меняется
    cam = pose.camera.copy()
    cam[:, 0] = -cam[:, 0]
    return PoseSequence(keypoints=kp, camera=cam, fps=pose.fps, width=pose.width,
                        height=pose.height, slowmo=pose.slowmo, model_name=pose.model_name)


def _resample(x: np.ndarray, t: np.ndarray, grid: np.ndarray) -> np.ndarray:
    """Линейная интерполяция по времени; вне записи — 0 (маска отдельным каналом)."""
    out = np.zeros((len(grid),) + x.shape[1:], dtype=np.float32)
    flat = x.reshape(len(x), -1)
    o = out.reshape(len(grid), -1)
    inside = (grid >= t[0]) & (grid <= t[-1])
    for j in range(flat.shape[1]):
        o[inside, j] = np.interp(grid[inside], t, flat[:, j])
    return out


def sequence(pose: PoseSequence, f: Features, takeoff_idx: int | None) -> np.ndarray:
    """(T_LEN, N_CH) признаков вокруг отрыва. pose — уже после fix_left_right."""
    kp = interp_nan(pose.keypoints[..., :2].astype(float))
    hip = (kp[:, 23] + kp[:, 24]) / 2
    rel = (kp[:, JOINTS] - hip[:, None, :]) / max(f.scale, 1e-6)          # (N, 19, 2)
    vel = np.gradient(np.stack([f.hip_x, f.hip_elev], axis=1), f.dt, axis=0)
    rot_v = np.gradient(f.rotation, f.dt) / 1000.0
    ch = np.concatenate([
        rel.reshape(len(rel), -1),
        np.clip(vel, -10, 10),                       # скорость таза с учётом камеры, рост/с
        f.foot_elev, f.hip_elev[:, None],            # высоты над льдом
        f.tilt[:, None] / 90.0,
        np.clip(rot_v, -3, 3)[:, None],              # скорость вращения (знак = направление)
        f.facing_x[:, None],
        f.knee / 180.0,
        f.arm_width[:, None],
    ], axis=1)
    ch = np.nan_to_num(ch, nan=0.0, posinf=0.0, neginf=0.0)
    t_c = float(f.t[takeoff_idx]) if takeoff_idx is not None else float(f.t[len(f.t) // 2])
    grid = t_c + (np.arange(T_LEN) - PRE_S * RATE) / RATE
    out = _resample(ch, f.t, grid)
    present = ((grid >= f.t[0]) & (grid <= f.t[-1])).astype(np.float32)
    vis = np.interp(grid, f.t, f.visible.astype(float), left=0, right=0) * present
    return np.concatenate([out, vis[:, None].astype(np.float32)], axis=1)


@dataclass
class Prediction:
    kind: str                 # T S Lo F Lz A или 'none'
    kind_p: float
    revs: int
    revs_p: float
    kind_probs: dict

    @property
    def jump(self) -> str | None:
        return None if self.kind == 'none' else f'{self.revs}{self.kind}'


def _softmax(z):
    z = z - z.max()
    e = np.exp(z)
    return e / e.sum()


@lru_cache(maxsize=4)
def _session(path: str):
    import onnxruntime as ort
    return ort.InferenceSession(path, providers=['CPUExecutionProvider'])


def model_path(conf: dict | None = None) -> Path:
    default = Path(__file__).resolve().parents[3] / 'ml_models' / 'jump_classifier.onnx'
    return Path((conf or {}).get('LEARNED_MODEL_PATH') or default)


def available(conf: dict | None = None) -> bool:
    if not (conf or {}).get('LEARNED_RECOGNITION', True):
        return False
    try:
        import onnxruntime  # noqa: F401
    except ImportError:
        return False
    return model_path(conf).exists()


def model_info(conf: dict | None = None) -> dict:
    p = model_path(conf).with_suffix('.json')
    return json.loads(p.read_text(encoding='utf-8')) if p.exists() else {}


def predict(x: np.ndarray, conf: dict | None = None) -> Prediction:
    sess = _session(str(model_path(conf)))
    kind_logits, rev_logits = sess.run(None, {'x': x[None].astype(np.float32)})
    pk, pr = _softmax(kind_logits[0]), _softmax(rev_logits[0])
    k, r = int(pk.argmax()), int(pr.argmax())
    return Prediction(kind=KINDS7[k], kind_p=float(pk[k]), revs=r + 1, revs_p=float(pr[r]),
                      kind_probs={KINDS7[i]: round(float(p), 3) for i, p in enumerate(pk)})
