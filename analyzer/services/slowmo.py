"""Выбор движка замедления.

rife                  — нейросеть RIFE на GPU (основной режим);
mci / blend / duplicate — CPU-алгоритмы FFmpeg (запасной путь, если GPU недоступен).
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from . import ffmpeg, rife
from .ffmpeg import ProgressCb, VideoInfo

log = logging.getLogger(__name__)

CPU_MODES = ('mci', 'blend', 'duplicate')


@dataclass
class SlowmoResult:
    info: VideoInfo
    engine: str            # фактически использованный движок
    fallback_reason: str = ''


def _conf(key, default=None):
    try:
        from django.conf import settings
        return settings.ANALYZER.get(key, default)
    except Exception:
        return default


def slow_down(src: str | Path, dst: str | Path, factor: float, engine: str = 'rife',
              progress: ProgressCb | None = None) -> SlowmoResult:
    if engine == 'rife':
        try:
            return SlowmoResult(rife.slow_down(src, dst, factor, progress), 'rife')
        except (rife.RifeError, OSError) as exc:
            if not _conf('RIFE_FALLBACK_TO_CPU', True):
                raise
            mode = _conf('RIFE_FALLBACK_MODE', 'mci')    # слабый сервер — 'blend'
            log.warning('RIFE недоступен, замедляю на CPU (FFmpeg %s): %s', mode, exc)
            info = ffmpeg.slow_down(src, dst, factor, mode, progress)
            return SlowmoResult(info, mode, fallback_reason=str(exc).splitlines()[0])
    if engine not in CPU_MODES:
        raise ValueError(f'Неизвестный режим замедления: {engine}')
    return SlowmoResult(ffmpeg.slow_down(src, dst, factor, engine, progress), engine)
