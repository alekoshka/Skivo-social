"""Ввод-вывод видео через FFmpeg (subprocess, без shell): распаковка в кадры, кодирование,
превью, а также CPU-замедление (minterpolate) — запасной путь, если GPU (RIFE) недоступен.

Основное замедление — нейросеть RIFE на GPU, см. services/rife.py и services/slowmo.py.
"""
from __future__ import annotations

import logging
import re
import shutil
import subprocess
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Callable

import cv2

log = logging.getLogger(__name__)

ProgressCb = Callable[[float], None]   # доля 0..1


class FFmpegError(RuntimeError):
    pass


def _conf(key, default=None):
    try:
        from django.conf import settings
        return settings.ANALYZER.get(key, default)
    except Exception:  # вне Django (скрипты, тесты моделей)
        return default


@lru_cache(maxsize=1)
def ffmpeg_binary() -> str:
    """settings → PATH → бинарник из пакета imageio-ffmpeg."""
    configured = _conf('FFMPEG_BINARY')
    if configured:
        return str(configured)
    found = shutil.which('ffmpeg')
    if found:
        return found
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception as exc:  # pragma: no cover
        raise FFmpegError(
            'FFmpeg не найден: установите его в PATH или `pip install imageio-ffmpeg`'
        ) from exc


@dataclass
class VideoInfo:
    fps: float
    frame_count: int
    width: int
    height: int
    duration: float


def probe(path: str | Path) -> VideoInfo:
    """Метаданные видео (OpenCV используется только для чтения свойств)."""
    cap = cv2.VideoCapture(str(path))
    if not cap.isOpened():
        raise FFmpegError(f'Не удалось открыть видео: {path}')
    try:
        fps = cap.get(cv2.CAP_PROP_FPS) or 0.0
        frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    finally:
        cap.release()
    if fps <= 0 or fps > 1000:
        raise FFmpegError(f'Некорректный FPS видео: {fps}')
    return VideoInfo(fps=fps, frame_count=frames, width=w, height=h, duration=frames / fps)


_TIME_RE = re.compile(r'out_time_us=(\d+)')


def _run(args: list[str], expected_duration: float | None = None,
         progress: ProgressCb | None = None) -> None:
    """Запуск ffmpeg с разбором `-progress pipe:1` для прогресс-бара."""
    cmd = [ffmpeg_binary(), '-hide_banner', '-nostdin', '-y', '-loglevel', 'error',
           '-progress', 'pipe:1', *args]
    log.info('ffmpeg: %s', ' '.join(cmd))
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, encoding='utf-8', errors='replace')
    assert proc.stdout is not None
    for line in proc.stdout:
        m = _TIME_RE.match(line.strip())
        if m and progress and expected_duration:
            progress(min(1.0, int(m.group(1)) / 1e6 / expected_duration))
    stderr = proc.stderr.read() if proc.stderr else ''
    if proc.wait() != 0:
        raise FFmpegError(f'FFmpeg завершился с ошибкой:\n{stderr[-2000:]}')


@lru_cache(maxsize=1)
def video_encoder() -> str:
    """'h264_nvenc' (кодирование на GPU), если работает с текущим драйвером, иначе 'libx264'."""
    choice = _conf('VIDEO_ENCODER', 'auto')
    if choice != 'auto':
        return choice
    try:
        r = subprocess.run([ffmpeg_binary(), '-hide_banner', '-loglevel', 'error', '-f', 'lavfi',
                            '-i', 'color=black:size=256x256:duration=0.1', '-c:v', 'h264_nvenc',
                            '-f', 'null', '-'], capture_output=True, timeout=30)
        if r.returncode == 0:
            return 'h264_nvenc'
        log.info('NVENC недоступен, кодируем libx264: %s',
                 r.stderr.decode('utf-8', 'replace').strip().splitlines()[-1:])
    except Exception as exc:
        log.info('NVENC недоступен (%s), кодируем libx264', exc)
    return 'libx264'


def h264_args(crf: int | None = None, preset: str | None = None) -> list[str]:
    """Кодирование H.264, которое играет любой браузер (GPU NVENC или CPU libx264)."""
    q = str(crf if crf is not None else _conf('X264_CRF', 18))
    if video_encoder() == 'h264_nvenc':
        codec = ['-c:v', 'h264_nvenc', '-preset', 'p5', '-rc', 'vbr', '-cq', q, '-b:v', '0']
    else:
        codec = ['-c:v', 'libx264', '-preset', preset or _conf('X264_PRESET', 'medium'), '-crf', q]
        if _conf('X264_THREADS', 0):
            # слабый сервер: меньше потоков и короткий lookahead — меньше памяти
            codec += ['-threads', str(_conf('X264_THREADS', 0)), '-x264-params', 'rc-lookahead=10']
    return [*codec, '-pix_fmt', 'yuv420p', '-movflags', '+faststart']


def extract_frames(src: str | Path, out_dir: str | Path, pattern: str = '%08d.png') -> int:
    """Распаковывает все кадры без пропусков/дублей. Возвращает число кадров."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    quality = ['-q:v', '2'] if pattern.endswith('.jpg') else []
    _run(['-i', str(src), '-an', '-fps_mode', 'passthrough', *quality, str(out_dir / pattern)])
    return len(list(out_dir.glob('*' + Path(pattern).suffix)))



def encode_frames(frames_dir: str | Path, dst: str | Path, fps: float,
                  pattern: str = '%08d.png', progress: ProgressCb | None = None,
                  expected_duration: float | None = None) -> VideoInfo:
    """Собирает последовательность кадров в H.264 MP4 с заданным fps."""
    Path(dst).parent.mkdir(parents=True, exist_ok=True)
    _run(['-framerate', f'{fps:.6g}', '-i', str(Path(frames_dir) / pattern), '-an',
          '-vf', 'scale=trunc(iw/2)*2:trunc(ih/2)*2', *h264_args(), str(dst)],
         expected_duration=expected_duration, progress=progress)
    return probe(dst)


def slow_motion_filter(factor: float, fps: float, mode: str = 'mci', max_side: int = 0) -> str:
    """Цепочка фильтров замедления.

    setpts растягивает время в `factor` раз; minterpolate досоздаёт кадры до исходного fps:
      mci       — по векторам движения (самое плавное);
      blend     — смешиванием соседних кадров;
      duplicate — без интерполяции (кадры повторяются, fps выставляется через -r).
    """
    if factor <= 1:
        raise ValueError('Коэффициент замедления должен быть > 1')
    # tpad: клон последнего кадра, иначе хвост видео не растягивается и теряется ~2 кадра
    # max_side — уменьшить кадр ДО интерполяции (mci считает каждый пиксель). Размер считает сам
    # FFmpeg по кадру после поворота (у видео с iPhone ширина/высота в метаданных бывают «до поворота»).
    chain = []
    if max_side:
        m = int(max_side)
        chain.append(f"scale='if(gte(iw,ih),min(iw,{m}),-2)':'if(gte(iw,ih),-2,min(ih,{m}))'")
    chain += ['tpad=stop_mode=clone:stop=2', f'setpts={factor:g}*PTS']
    fps_s = f'{fps:.6g}'
    if mode == 'mci':
        chain.append(f'minterpolate=fps={fps_s}:mi_mode=mci:mc_mode=aobmc:me_mode=bidir:vsbmc=1')
    elif mode == 'blend':
        chain.append(f'minterpolate=fps={fps_s}:mi_mode=blend')
    elif mode == 'duplicate':
        chain.append(f'fps={fps_s}')
    else:
        raise ValueError(f'Неизвестный режим замедления: {mode}')
    # libx264 + yuv420p требуют чётные размеры
    chain.append('scale=trunc(iw/2)*2:trunc(ih/2)*2')
    return ','.join(chain)


def slow_down(src: str | Path, dst: str | Path, factor: float, mode: str = 'mci',
              progress: ProgressCb | None = None) -> VideoInfo:
    """CPU-замедление в `factor` раз с сохранением FPS (запасной путь, если нет GPU)."""
    info = probe(src)
    Path(dst).parent.mkdir(parents=True, exist_ok=True)
    vf = slow_motion_filter(factor, info.fps, mode, _conf('SLOWMO_MAX_SIDE', 0))
    _run(['-i', str(src), '-vf', vf, '-an',
          '-r', f'{info.fps:.6g}', '-t', f'{info.duration * factor:.3f}', *h264_args(), str(dst)],
         expected_duration=info.duration * factor, progress=progress)
    return probe(dst)


def thumbnail(src: str | Path, dst: str | Path, at: float = 0.5, width: int = 480) -> None:
    Path(dst).parent.mkdir(parents=True, exist_ok=True)
    _run(['-ss', f'{at:.3f}', '-i', str(src), '-frames:v', '1',
          '-vf', f'scale={width}:-2', '-q:v', '3', str(dst)])


class RawVideoWriter:
    """Принимает RGB-кадры (numpy HxWx3 uint8) и кодирует их FFmpeg-ом в H.264.

    Используется для видео со скелетом, нарисованным Matplotlib.
    """

    def __init__(self, dst: str | Path, width: int, height: int, fps: float):
        Path(dst).parent.mkdir(parents=True, exist_ok=True)
        self.dst = str(dst)
        cmd = [ffmpeg_binary(), '-hide_banner', '-nostdin', '-y', '-loglevel', 'error',
               '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-s', f'{width}x{height}',
               '-r', f'{fps:.6g}', '-i', 'pipe:0', '-an',
               '-vf', 'scale=trunc(iw/2)*2:trunc(ih/2)*2', *h264_args(), self.dst]
        self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)

    def write(self, rgb) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write(rgb.tobytes())

    def close(self) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.close()
        stderr = self.proc.stderr.read().decode('utf-8', 'replace') if self.proc.stderr else ''
        if self.proc.wait() != 0:
            raise FFmpegError(f'FFmpeg (rawvideo) завершился с ошибкой:\n{stderr[-2000:]}')

    def __enter__(self):
        return self

    def __exit__(self, exc_type, *_):
        if exc_type is None:
            self.close()
        else:
            self.proc.kill()
