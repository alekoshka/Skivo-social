"""Ключевые кадры прыжка для ИИ-помощника: заход, отрыв, полёт, касание льда, выезд.

Берутся из видео «замедленное + скелет» (на нём видна поза модели №1), иначе из исходника.
Моменты — из отчёта (секунды реального времени); в замедленном файле t = t_real × замедление.
Кадр уменьшается (длинная сторона ≤ MAX_SIDE) и кодируется в JPEG. OpenCV — только чтение кадров.
"""
from __future__ import annotations

import logging

log = logging.getLogger(__name__)

MAX_SIDE = 640
JPEG_QUALITY = 80


def moments(report) -> list[tuple[str, float]]:
    """[(фаза, время в реальных секундах)] — только то, что есть в отчёте."""
    out: list[tuple[str, float]] = []
    takeoff, landing = report.takeoff_time, report.landing_time
    air = (report.phases or {}).get('air')
    if takeoff is not None:
        out.append(('approach', max(0.0, takeoff - 0.4)))
        out.append(('takeoff', takeoff))
    if air and len(air) == 2:
        out.append(('air', (float(air[0]) + float(air[1])) / 2))
    elif takeoff is not None and landing is not None:
        out.append(('air', (takeoff + landing) / 2))
    if landing is not None:
        out.append(('landing', landing))
        out.append(('exit', landing + 0.4))
    return out


def _source(video):
    """(путь к файлу, множитель времени) — скелет, иначе исходник."""
    for field, slowed in (('skeleton', True), ('original', False)):
        f = getattr(video, field)
        if f:
            try:
                path = f.path
            except (NotImplementedError, ValueError):
                continue
            return path, (float(video.slowmo_factor or 1) if slowed else 1.0)
    return None, 1.0


def extract(video, report) -> list[dict]:
    """[{'phase', 'time_s', 'jpeg'}]; пусто, если файла нет или кадры не читаются."""
    path, factor = _source(video)
    points = moments(report)
    if not path or not points:
        return []
    try:
        import cv2
    except ImportError:   # pragma: no cover
        return []
    frames = []
    cap = cv2.VideoCapture(path)
    try:
        if not cap.isOpened():
            return []
        for phase, t in points:
            cap.set(cv2.CAP_PROP_POS_MSEC, t * factor * 1000.0)
            ok, frame = cap.read()
            if not ok or frame is None:
                continue
            h, w = frame.shape[:2]
            scale = min(1.0, MAX_SIDE / max(h, w))
            if scale < 1.0:
                frame = cv2.resize(frame, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)
            ok, buf = cv2.imencode('.jpg', frame, [cv2.IMWRITE_JPEG_QUALITY, JPEG_QUALITY])
            if ok:
                frames.append({'phase': phase, 'time_s': round(t, 2), 'jpeg': buf.tobytes()})
    except Exception:  # noqa: BLE001 — кадры необязательны: без них остаются цифры анализа
        log.exception('keyframes: extraction failed')
        return []
    finally:
        cap.release()
    return frames
