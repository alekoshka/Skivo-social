"""Контракт между моделью позы (№1), моделью оценки (№2) и сайтом.

Чистый Python + numpy (без Django), чтобы модели можно было обучать и тестировать отдельно.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Protocol

import numpy as np

# Индексы точек MediaPipe Pose (33 точки)
NOSE = 0
L_SHOULDER, R_SHOULDER = 11, 12
L_ELBOW, R_ELBOW = 13, 14
L_WRIST, R_WRIST = 15, 16
L_HIP, R_HIP = 23, 24
L_KNEE, R_KNEE = 25, 26
L_ANKLE, R_ANKLE = 27, 28
L_HEEL, R_HEEL = 29, 30
L_FOOT, R_FOOT = 31, 32
NUM_LANDMARKS = 33

# Кости для отрисовки: (a, b, сторона) — сторона: 'L' / 'R' / 'C'
BONES = [
    (L_SHOULDER, R_SHOULDER, 'C'), (L_HIP, R_HIP, 'C'),
    (L_SHOULDER, L_HIP, 'L'), (R_SHOULDER, R_HIP, 'R'),
    (L_SHOULDER, L_ELBOW, 'L'), (L_ELBOW, L_WRIST, 'L'),
    (R_SHOULDER, R_ELBOW, 'R'), (R_ELBOW, R_WRIST, 'R'),
    (L_HIP, L_KNEE, 'L'), (L_KNEE, L_ANKLE, 'L'), (L_ANKLE, L_HEEL, 'L'),
    (L_HEEL, L_FOOT, 'L'), (L_ANKLE, L_FOOT, 'L'),
    (R_HIP, R_KNEE, 'R'), (R_KNEE, R_ANKLE, 'R'), (R_ANKLE, R_HEEL, 'R'),
    (R_HEEL, R_FOOT, 'R'), (R_ANKLE, R_FOOT, 'R'),
]


@dataclass
class PoseSequence:
    """Выход модели №1.

    keypoints   — (N, 33, 4): x, y в пикселях кадра, z (глубина, масштаб как у x), visibility;
                  NaN, если человек в кадре не найден;
    camera      — (N, 2): накопленное смещение камеры (dx, dy) в пикселях относительно кадра 0;
                  «мировая» координата точки = keypoints[..., :2] + camera;
    fps         — fps видео, по которому считали позу (замедленного);
    slowmo      — во сколько раз это видео замедлено (для перевода в реальное время).
    """
    keypoints: np.ndarray
    camera: np.ndarray
    fps: float
    width: int
    height: int
    slowmo: float = 1.0
    model_name: str = ''

    @property
    def n_frames(self) -> int:
        return int(self.keypoints.shape[0])

    @property
    def real_dt(self) -> float:
        """Шаг между кадрами в секундах реального времени."""
        return 1.0 / (self.fps * self.slowmo)

    def real_time(self, frame: int | np.ndarray):
        return np.asarray(frame) * self.real_dt

    def world_xy(self) -> np.ndarray:
        """(N, 33, 2) — координаты с компенсацией панорамирования камеры."""
        return self.keypoints[..., :2] + self.camera[:, None, :]

    def save(self, path: str | Path) -> None:
        np.savez_compressed(path, keypoints=self.keypoints, camera=self.camera,
                            meta=np.array([self.fps, self.width, self.height, self.slowmo]),
                            model_name=np.array(self.model_name))

    @classmethod
    def load(cls, path: str | Path) -> 'PoseSequence':
        d = np.load(path)
        fps, w, h, slowmo = d['meta']
        return cls(keypoints=d['keypoints'], camera=d['camera'], fps=float(fps),
                   width=int(w), height=int(h), slowmo=float(slowmo),
                   model_name=str(d['model_name']))


@dataclass
class JumpContext:
    """Что известно о прыжке до анализа (из формы загрузки)."""
    declared_jump: str          # '3Lz' или '' — не заявлен, модель распознаёт сама
    rotation_direction: str     # 'ccw' | 'cw' | 'auto' (определить по вращению)

    @property
    def expected_landing_foot(self) -> str:
        return 'R' if self.rotation_direction == 'ccw' else 'L'


@dataclass
class Note:
    """Языконезависимое сообщение: код из knowledge.NOTES + параметры для подстановки."""
    code: str
    params: dict = field(default_factory=dict)


@dataclass
class DetectedError:
    code: str                   # ключ из knowledge.ERRORS
    start: float                # секунды реального времени
    end: float
    confidence: float = 1.0
    detail: Note | None = None  # уточнение («левая рука», «не хватает 120°»)


@dataclass
class Assessment:
    """Выход модели №2."""
    jump_detected: bool
    executed_jump: str | None               # фактический прыжок (после срыва — ниже заявленного)
    rotation_mark: str | None               # None | 'q' | '<' | '<<'
    rotation_deg: float | None              # измеренный поворот в воздухе
    rotation_confidence: float
    takeoff_time: float | None
    landing_time: float | None
    phases: dict[str, tuple[float, float]] = field(default_factory=dict)
    errors: list[DetectedError] = field(default_factory=list)
    strengths: list[Note] = field(default_factory=list)  # что сделано хорошо / усложнения
    warnings: list[Note] = field(default_factory=list)   # что модель не смогла оценить надёжно
    metrics: dict[str, float | str | None] = field(default_factory=dict)
    series: dict[str, list[float]] = field(default_factory=dict)  # ряды для графиков
    model_name: str = ''
    perfect: bool = False
    # Распознавание прыжка: target_jump — что пытались прыгнуть (тип + обороты), по нему
    # считаются недокрут/срыв; recognized_kind — тип по заходу/толчку (T, S, Lo, F, Lz, A)
    target_jump: str | None = None
    rotation_direction: str | None = None   # итоговое направление ('ccw' | 'cw')
    recognized_kind: str | None = None
    recognition_confidence: float = 0.0
    recognition: list[Note] = field(default_factory=list)   # почему распознан так
    # Элементы без оценки: [{'code': 'spin'|'step_sequence'|'spread_eagle'|'ina_bauer',
    #                        'start': с, 'end': с}]
    elements: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


class PoseEstimator(Protocol):
    name: str

    def estimate(self, video_path: str | Path, slowmo: float, progress=None) -> PoseSequence: ...


class JumpAssessor(Protocol):
    name: str

    def assess(self, pose: PoseSequence, ctx: JumpContext) -> Assessment: ...
