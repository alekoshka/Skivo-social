"""Оркестрация обработки видео (Django-слой).

uploaded → slowing (RIFE на GPU) → pose (модель №1) → analyzing (модель №2 + скоринг)
→ rendering (Matplotlib → FFmpeg) → done | failed

Обработка идёт в фоновом потоке. Для продакшена заменить `start_processing` на задачу
Celery/RQ — сигнатура та же.
"""
from __future__ import annotations

import logging
import threading
import traceback
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.db import close_old_connections, transaction
from django.utils.module_loading import import_string

from . import ffmpeg, scoring, skeleton, slowmo
from .assessment.base import Assessment, JumpContext, Note
from .assessment.cleanup import fix_left_right
from .assessment.knowledge import ERRORS

log = logging.getLogger(__name__)

# Доли общего прогресса по этапам
STAGES = {'slowing': (0, 45), 'pose': (45, 70), 'analyzing': (70, 75), 'rendering': (75, 100)}

_running: set[int] = set()
_lock = threading.Lock()


def get_pose_estimator():
    return import_string(settings.ANALYZER['POSE_ESTIMATOR'])()


def get_assessor():
    return import_string(settings.ANALYZER['JUMP_ASSESSOR'])()


def is_running(video_id: int) -> bool:
    with _lock:
        return video_id in _running


def mark_if_interrupted(video) -> bool:
    """Фоновый поток погибает при перезапуске сервера (в т.ч. автоперезагрузке runserver),
    и видео навсегда остаётся «в обработке». Если поток не идёт, а статус не менялся
    дольше STALE_PROCESSING_S — помечаем как прерванное (можно «Переобработать»)."""
    from django.utils import timezone

    from ..models import Video
    stale_s = settings.ANALYZER.get('STALE_PROCESSING_S', 180)
    if not video.is_processing or is_running(video.pk):
        return False
    if (timezone.now() - video.updated_at).total_seconds() < stale_s:
        return False
    Video.objects.filter(pk=video.pk).update(
        status=Video.Status.FAILED, error_message='interrupted')
    video.status, video.error_message = Video.Status.FAILED, 'interrupted'
    return True


def start_processing(video_id: int) -> bool:
    """Запускает обработку в фоне. False — если это видео уже обрабатывается."""
    with _lock:
        if video_id in _running or len(_running) >= settings.ANALYZER.get('MAX_PARALLEL_JOBS', 2):
            return False
        _running.add(video_id)
    threading.Thread(target=_worker, args=(video_id,), daemon=True,
                     name=f'video-{video_id}').start()
    return True


def _worker(video_id: int) -> None:
    close_old_connections()
    try:
        process_video(video_id)
    finally:
        with _lock:
            _running.discard(video_id)
        close_old_connections()


def _set(video, status=None, progress=None, **fields):
    from ..models import Video
    if status:
        video.status = status
    if progress is not None:
        video.progress = int(progress)
    for k, v in fields.items():
        setattr(video, k, v)
    from django.utils import timezone
    Video.objects.filter(pk=video.pk).update(
        status=video.status, progress=video.progress, updated_at=timezone.now(),
        **{k: getattr(video, k) for k in fields})


def _stage_cb(video, stage):
    lo, hi = STAGES[stage]
    last = [-1]

    def cb(frac: float):
        p = int(lo + (hi - lo) * max(0.0, min(1.0, frac)))
        if p != last[0]:
            last[0] = p
            _set(video, progress=p)
    return cb


def _media_path(name: str) -> Path:
    p = Path(settings.MEDIA_ROOT) / name
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def process_video(video_id: int) -> None:
    """Полная синхронная обработка (вызывается из потока, тестов или shell)."""
    from ..models import Video
    video = Video.objects.get(pk=video_id)
    try:
        video.clear_results()
        src = Path(video.original.path)
        stem = f'{video.pk}_{src.stem}'[:80]

        # 0. Метаданные
        info = ffmpeg.probe(src)
        _set(video, 'slowing', 0, error_message='', fps=info.fps, frame_count=info.frame_count,
             width=info.width, height=info.height, duration=info.duration)

        thumb_name = f'videos/thumbs/{stem}.jpg'
        ffmpeg.thumbnail(src, _media_path(thumb_name), at=min(0.5, info.duration / 2))

        # 1. Замедление — RIFE на GPU (или CPU-запасной путь)
        slowed_name = f'videos/slowed/{stem}_x{video.slowmo_factor:g}.mp4'
        slow = slowmo.slow_down(src, _media_path(slowed_name), video.slowmo_factor,
                                video.interpolation, progress=_stage_cb(video, 'slowing'))
        _set(video, 'pose', STAGES['pose'][0], slowed=slowed_name, thumbnail=thumb_name,
             slowmo_engine=slow.engine)

        # 2. Модель №1 — поза (по замедленному видео)
        estimator = get_pose_estimator()
        pose = estimator.estimate(_media_path(slowed_name), slowmo=video.slowmo_factor,
                                  progress=_stage_cb(video, 'pose'))
        # Корпус не может скручиваться «бантиком»: исправляем путаницу сторон до сохранения
        pose, _lr = fix_left_right(pose)
        pose_name = f'poses/{stem}.npz'
        pose.save(_media_path(pose_name))
        _set(video, 'analyzing', STAGES['analyzing'][0], pose_data=pose_name)

        # 3. Модель №2 — оценка прыжка + протокол
        assessor = get_assessor()
        ctx = JumpContext(video.declared_jump or '', video.rotation_direction or 'auto')
        assessment = assessor.assess(pose, ctx)
        if slow.fallback_reason:
            assessment.warnings.append(Note('slowmo_fallback', {'reason': slow.fallback_reason}))
        save_report(video, assessment, models_info={
            'pose': estimator.name, 'assessor': assessor.name, 'slowmo': slow.engine})
        _set(video, 'rendering', STAGES['rendering'][0])

        # 4. Скелет поверх замедленного видео — Matplotlib → FFmpeg
        skel_name = f'videos/skeleton/{stem}_x{video.slowmo_factor:g}.mp4'
        skeleton.render_skeleton_video(_media_path(slowed_name), pose, assessment,
                                       _media_path(skel_name),
                                       progress=_stage_cb(video, 'rendering'))
        _set(video, 'done', 100, skeleton=skel_name)
    except Exception as exc:
        log.exception('Ошибка обработки видео %s', video_id)
        _set(video, 'failed', error_message=f'{exc}\n\n{traceback.format_exc()[-3000:]}')
    _notify_owner(video)


def _notify_owner(video) -> None:
    """Уведомление владельцу видео (profiles.notify); сбой уведомления не ломает обработку."""
    try:
        from profiles.notify import analysis_finished
        analysis_finished(video)
    except Exception:  # noqa: BLE001
        log.exception('Не удалось отправить уведомление о видео %s', video.pk)


def _note(n: Note | None) -> dict:
    return {'code': n.code, 'params': n.params} if n else {}


@transaction.atomic
def save_report(video, assessment: Assessment, models_info: dict):
    """Сохраняет протокол. Только коды и числа — тексты собирает presenters.py."""
    from ..models import JumpError, JumpReport
    c = settings.ANALYZER
    min_conf = c.get('MIN_ERROR_CONFIDENCE', 0.6)
    codes = {e.code for e in assessment.errors}
    fall = 'fall' in codes
    reductions = [ERRORS[e.code].goe for e in assessment.errors
                  if e.code in ERRORS and e.confidence >= min_conf]
    executed = assessment.executed_jump if assessment.jump_detected else None
    # Базовая стоимость — по распознанному прыжку (тип по заходу/толчку + обороты)
    target = assessment.target_jump or video.declared_jump or None
    line = scoring.score_element(target, executed, assessment.rotation_mark, reductions, fall)

    V = JumpReport.Verdict
    if not assessment.jump_detected and not video.declared_jump:
        verdict = V.NO_JUMP          # в видео нет прыжка — только элементы без оценки
    elif not assessment.jump_detected or executed is None:
        verdict = V.ABORTED if not assessment.jump_detected else V.POPPED
    elif fall:
        verdict = V.FALL
    elif 'popped' in codes:
        verdict = V.POPPED
    elif assessment.perfect:
        verdict = V.PERFECT
    elif codes <= {'weak_landing', 'under_q'}:
        verdict = V.CLEAN
    else:
        verdict = V.ERRORS

    report = JumpReport.objects.create(
        video=video,
        declared_jump=video.declared_jump,
        recognized_jump=target or '',
        recognition_confidence=assessment.recognition_confidence,
        recognition=[_note(n) for n in assessment.recognition],
        executed_jump=executed or '',
        rotation_direction=assessment.rotation_direction or '',
        info_marks=' '.join(line.marks),
        base_value_declared=line.base_value_declared,
        base_value=line.base_value,
        goe=line.goe,
        goe_value=line.goe_value,
        deductions=line.deductions,
        total=line.total if executed else Decimal('0'),
        verdict=verdict,
        strengths=[_note(n) for n in assessment.strengths],
        warnings=[_note(n) for n in assessment.warnings],
        takeoff_time=assessment.takeoff_time,
        landing_time=assessment.landing_time,
        phases={k: list(v) for k, v in assessment.phases.items()},
        elements=assessment.elements,
        metrics=assessment.metrics,
        series=assessment.series,
        models_info=models_info,
    )
    for e in assessment.errors:
        spec = ERRORS[e.code]
        JumpError.objects.create(
            report=report, code=e.code, severity=spec.severity,
            start_time=max(0.0, e.start), end_time=max(e.end, e.start),
            goe_reduction=spec.goe if e.confidence >= min_conf else 0,
            detail=_note(e.detail), confidence=e.confidence,
        )
    return report


def chart_path(report, lang: str) -> Path:
    """Графики на нужном языке рендерятся по первому запросу и кэшируются в media."""
    path = _media_path(f'{report.chart_dir}/{lang}.png')
    if not path.exists():
        skeleton.render_charts(report, path)
    return path
