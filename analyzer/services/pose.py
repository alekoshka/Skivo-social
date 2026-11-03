"""ИИ-модель №1 — оценка позы спортсмена (MediaPipe Pose Landmarker).

Работает по ЗАМЕДЛЕННОМУ видео. Попутно оценивает панорамирование камеры
(cv2.phaseCorrelate по фону без спортсмена), чтобы модель №2 могла отличить
прыжок от движения камеры.
"""
from __future__ import annotations

import logging
import urllib.request
from pathlib import Path

import cv2
import numpy as np

from .assessment.base import NUM_LANDMARKS, PoseSequence

log = logging.getLogger(__name__)


def _conf(key, default=None):
    try:
        from django.conf import settings
        return settings.ANALYZER.get(key, default)
    except Exception:
        return default


def ensure_model(path: str | Path | None = None, url: str | None = None) -> Path:
    """Скачивает веса MediaPipe при первом запуске."""
    path = Path(path or _conf('POSE_MODEL_PATH', 'ml_models/pose_landmarker_full.task'))
    if not path.exists():
        url = url or _conf('POSE_MODEL_URL')
        if not url:
            raise FileNotFoundError(f'Нет файла модели позы: {path}')
        path.parent.mkdir(parents=True, exist_ok=True)
        log.info('Скачиваю модель позы %s', url)
        tmp = path.with_suffix('.part')
        urllib.request.urlretrieve(url, tmp)
        tmp.replace(path)
    return path


class CameraMotionEstimator:
    """Оценивает сдвиг камеры между соседними кадрами по фону.

    Спортсмена закрываем маской (bbox по ключевым точкам), иначе корреляция «прилипнет» к нему.
    """

    def __init__(self, scale: float = 0.25):
        self.scale = scale
        self.prev: np.ndarray | None = None
        self.window: np.ndarray | None = None
        self.total = np.zeros(2)

    def update(self, bgr: np.ndarray, person_xy: np.ndarray | None) -> np.ndarray:
        small = cv2.resize(bgr, None, fx=self.scale, fy=self.scale, interpolation=cv2.INTER_AREA)
        gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY).astype(np.float32)
        if person_xy is not None and np.isfinite(person_xy).any():
            pts = person_xy[np.isfinite(person_xy).all(axis=1)] * self.scale
            if len(pts):
                x0, y0 = np.maximum(pts.min(axis=0) - 15, 0).astype(int)
                x1, y1 = (pts.max(axis=0) + 15).astype(int)
                gray[y0:y1, x0:x1] = gray.mean()
        if self.window is None:
            self.window = cv2.createHanningWindow(gray.shape[::-1], cv2.CV_32F)
        if self.prev is not None:
            (dx, dy), response = cv2.phaseCorrelate(self.prev, gray, self.window)
            if response > 0.05 and abs(dx) < gray.shape[1] / 4 and abs(dy) < gray.shape[0] / 4:
                # фон уехал на (dx,dy) → камера сдвинулась на (−dx,−dy)
                self.total -= np.array([dx, dy]) / self.scale
        self.prev = gray
        return self.total.copy()


class MediaPipePoseEstimator:
    name = 'mediapipe-pose-landmarker-full'

    def __init__(self, model_path: str | Path | None = None):
        self.model_path = ensure_model(model_path)

    def _landmarker(self):
        from mediapipe.tasks.python import BaseOptions, vision
        opts = vision.PoseLandmarkerOptions(
            base_options=BaseOptions(model_asset_path=str(self.model_path)),
            running_mode=vision.RunningMode.VIDEO,
            num_poses=1,
            min_pose_detection_confidence=0.5,
            min_tracking_confidence=0.5,
        )
        return vision.PoseLandmarker.create_from_options(opts)

    def estimate(self, video_path: str | Path, slowmo: float = 1.0, progress=None) -> PoseSequence:
        import mediapipe as mp

        cap = cv2.VideoCapture(str(video_path))
        if not cap.isOpened():
            raise RuntimeError(f'Не удалось открыть видео: {video_path}')
        fps = cap.get(cv2.CAP_PROP_FPS)
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT)) or 1
        w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))

        kps, cams = [], []
        camera = CameraMotionEstimator()
        prev_xy = None
        with self._landmarker() as landmarker:
            i = 0
            while True:
                ok, frame = cap.read()
                if not ok:
                    break
                rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                res = landmarker.detect_for_video(
                    mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb), int(i * 1000 / fps))
                arr = np.full((NUM_LANDMARKS, 4), np.nan, dtype=np.float32)
                if res.pose_landmarks:
                    for j, lm in enumerate(res.pose_landmarks[0]):
                        arr[j] = (lm.x * w, lm.y * h, lm.z * w, lm.visibility)
                    prev_xy = arr[:, :2]
                kps.append(arr)
                cams.append(camera.update(frame, prev_xy))
                i += 1
                if progress and i % 10 == 0:
                    progress(min(1.0, i / total))
        cap.release()
        if not kps:
            raise RuntimeError('В видео нет кадров')
        return PoseSequence(keypoints=np.stack(kps), camera=np.stack(cams).astype(np.float32),
                            fps=fps, width=w, height=h, slowmo=slowmo, model_name=self.name)
