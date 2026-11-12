"""Замедление нейросетью RIFE (Real-Time Intermediate Flow Estimation) на GPU.

Используется rife-ncnn-vulkan: RIFE v4.6 на ncnn + Vulkan — работает на видеокартах
NVIDIA/AMD/Intel без PyTorch/CUDA. Модель v4.x умеет любое число промежуточных кадров
(`-n`), поэтому замедление в K раз = N·K кадров на исходном fps.

Схема: FFmpeg распаковывает кадры → RIFE (GPU) строит промежуточные → FFmpeg кодирует H.264.
"""
from __future__ import annotations

import logging
import os
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from . import ffmpeg
from .ffmpeg import ProgressCb, VideoInfo

log = logging.getLogger(__name__)
FRAME_PATTERN = '%08d.jpg'      # JPEG (q≈2) в ~10 раз меньше PNG: 30 с видео ×4 — единицы ГБ
STALE_TMP_HOURS = 6


class RifeError(RuntimeError):
    pass


def _conf(key, default=None):
    try:
        from django.conf import settings
        return settings.ANALYZER.get(key, default)
    except Exception:
        return default


def rife_binary() -> Path:
    path = Path(_conf('RIFE_BINARY', 'ml_models/rife/rife-ncnn-vulkan.exe'))
    if not path.exists():
        raise RifeError(
            f'Не найден {path}. Скачайте модели: python manage.py download_models')
    return path


def rife_model() -> Path:
    path = Path(_conf('RIFE_MODEL', 'ml_models/rife/rife-v4.6'))
    if not (path / 'flownet.param').exists():
        raise RifeError(f'Не найдена модель RIFE: {path}')
    return path


def interpolate(in_dir: Path, out_dir: Path, target_frames: int,
                progress: ProgressCb | None = None) -> None:
    """Запускает RIFE: из кадров in_dir строит ровно target_frames кадров в out_dir."""
    out_dir.mkdir(parents=True, exist_ok=True)
    cmd = [str(rife_binary()), '-i', str(in_dir), '-o', str(out_dir),
           '-n', str(target_frames), '-m', str(rife_model()),
           '-j', str(_conf('RIFE_THREADS', '1:2:2')), '-f', FRAME_PATTERN]
    gpu = _conf('RIFE_GPU_ID', 'auto')
    if gpu != 'auto':
        cmd += ['-g', str(gpu)]
    log.info('RIFE: %s', ' '.join(cmd))
    # rife-ncnn-vulkan ищет vcomp140.dll рядом с собой — запускаем из его папки
    proc = subprocess.Popen(cmd, cwd=str(rife_binary().parent), stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE)
    out_chunks: list[bytes] = []
    reader = threading.Thread(target=lambda: out_chunks.append(proc.stderr.read()), daemon=True)
    reader.start()
    while proc.poll() is None:
        if progress:
            progress(min(1.0, len(list(out_dir.glob('*.jpg'))) / target_frames))
        time.sleep(0.5)
    reader.join(timeout=5)
    proc.stdout.close()
    err = b''.join(out_chunks).decode('utf-8', 'replace')
    made = len(list(out_dir.glob('*.jpg')))
    if proc.returncode != 0 or made < target_frames:
        raise RifeError(f'RIFE завершился с кодом {proc.returncode}, кадров {made}/{target_frames}:\n'
                        f'{err[-2000:]}')
    if progress:
        progress(1.0)


def cleanup_stale_tmp(hours: float = STALE_TMP_HOURS) -> None:
    """Удаляет временные папки RIFE, брошенные прерванной обработкой (перезапуск сервера)."""
    import time as _time
    for d in Path(tempfile.gettempdir()).glob('rife_*'):
        try:
            if d.is_dir() and _time.time() - os.path.getmtime(d) > hours * 3600:
                shutil.rmtree(d, ignore_errors=True)
        except OSError:
            pass


def slow_down(src: str | Path, dst: str | Path, factor: float,
              progress: ProgressCb | None = None) -> VideoInfo:
    """Замедляет видео в `factor` раз нейросетью RIFE, fps сохраняется."""
    if factor <= 1:
        raise ValueError('Коэффициент замедления должен быть > 1')
    info = ffmpeg.probe(src)

    def stage(lo, hi):
        return (lambda f: progress(lo + (hi - lo) * f)) if progress else None

    cleanup_stale_tmp()
    tmp = Path(tempfile.mkdtemp(prefix='rife_'))
    try:
        n = ffmpeg.extract_frames(src, tmp / 'in', FRAME_PATTERN)
        if n < 2:
            raise RifeError('Слишком мало кадров для интерполяции')
        if progress:
            progress(0.05)
        target = int(round(n * factor))
        interpolate(tmp / 'in', tmp / 'out', target, progress=stage(0.05, 0.9))
        return ffmpeg.encode_frames(tmp / 'out', dst, info.fps, FRAME_PATTERN,
                                    progress=stage(0.9, 1.0), expected_duration=target / info.fps)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
