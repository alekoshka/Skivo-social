"""Попытки спортсмена: сборка данных для наблюдений, истории и сравнения (Django-слой).

Сопоставимые попытки — тот же спортсмен, тот же вид прыжка и то же число оборотов
(код прыжка: распознанный, а если его нет — заявленный).

`viewer` — пользователь, для которого собираются данные: в историю, образцы и сравнение
попадают только видео, которые он может видеть (permissions.visible_videos). None —
гость (только общедоступные видео).
"""
from __future__ import annotations

from .models import JumpReport, Observation, Video
from .permissions import visible_videos
from .services.assessment import observations as obs


def jump_code(video: Video, report: JumpReport | None) -> str:
    return ((report.recognized_jump if report else '') or video.declared_jump or '')


def split_code(code: str) -> tuple[str, str]:
    """'3Lz' → ('Lz', '3'); '' → ('', '')."""
    return (code[1:], code[:1]) if code else ('', '')


def manual_marks(video: Video) -> dict:
    return {o.key: {'state': o.state, 'flagged': o.flagged, 'reason': o.reason, 'time_s': o.time_s}
            for o in video.observations.all()}


def build_attempt(video: Video, report: JumpReport | None) -> obs.Attempt:
    phases = (report.metrics or {}).get('phases') if report else None
    return obs.Attempt(
        id=video.pk,
        phases=phases,
        diagnoses=list((report.metrics or {}).get('diagnoses', [])) if report else [],
        errors=[(e.code, e.start_time, e.end_time) for e in report.errors.all()] if report else [],
        has_report=report is not None,
        fps=video.fps,
        manual=manual_marks(video),
    )


def _report(video: Video) -> JumpReport | None:
    return JumpReport.objects.filter(video=video).prefetch_related('errors').first()


def athlete_attempts(video: Video, viewer=None):
    """Все видимые попытки этого спортсмена (или только эта, если спортсмен не указан)."""
    if not video.athlete_id:
        qs = Video.objects.filter(pk=video.pk)
    else:
        qs = visible_videos(viewer, Video.objects.filter(athlete_id=video.athlete_id)) \
            | Video.objects.filter(pk=video.pk)
    return qs.select_related('report', 'athlete').prefetch_related('observations', 'report__errors')


def _safe_report(video: Video):
    try:
        return video.report
    except JumpReport.DoesNotExist:
        return None


def successful_refs(video: Video, code: str, ref_id: int | None = None,
                    viewer=None) -> list[tuple[Video, obs.Attempt]]:
    """Удачные сопоставимые попытки этого спортсмена (или одна выбранная)."""
    if not code:
        return []
    out = []
    for v in athlete_attempts(video, viewer).exclude(pk=video.pk):
        r = _safe_report(v)
        if ref_id is not None and v.pk != ref_id:
            continue
        if r is None or jump_code(v, r) != code:
            continue
        if ref_id is None and r.verdict not in obs.SUCCESS_VERDICTS:
            continue
        out.append((v, build_attempt(v, r)))
    return out


def observations_for(video: Video, report: JumpReport | None, ref_id: int | None = None,
                     viewer=None):
    code = jump_code(video, report)
    refs = successful_refs(video, code, ref_id, viewer)
    results = obs.evaluate(build_attempt(video, report), [a for _, a in refs])
    return results, [v for v, _ in refs]


def history(video: Video, kind: str | None, revs: str | None, viewer=None):
    """Строки истории + «что повторяется» среди сопоставимых попыток с фильтром."""
    rows, evaluated = [], []
    for v in athlete_attempts(video, viewer).order_by('-created_at'):
        r = _safe_report(v)
        code = jump_code(v, r)
        k, n = split_code(code)
        if kind and k != kind or revs and n != revs:
            continue
        refs = successful_refs(v, code, viewer=viewer)
        results = obs.evaluate(build_attempt(v, r), [a for _, a in refs])
        att = build_attempt(v, r)
        rows.append({'video': v, 'report': r, 'code': code, 'kind': k, 'revs': n,
                     'results': results,
                     'n_evaluated': sum(x.state == 'evaluated' for x in results),
                     'n_poor': sum(x.state == 'poor' for x in results),
                     'flagged': [x for x in results if x.state == 'evaluated' and x.flagged]})
        evaluated.append((att, results))
    return rows, obs.repeats(evaluated)


def compare_candidates(video: Video, code: str, viewer=None):
    """Список для выбора второй попытки: сначала тот же спортсмен и тот же прыжок."""
    same, other_jumps, others = [], [], []
    qs = visible_videos(viewer, Video.objects.exclude(pk=video.pk))
    for v in qs.select_related('report', 'athlete').order_by('-created_at'):
        if not (v.slowed or v.skeleton or v.original):
            continue
        r = _safe_report(v)
        c = jump_code(v, r)
        if video.athlete_id and v.athlete_id == video.athlete_id:
            (same if code and c == code else other_jumps).append((v, c))
        else:
            others.append((v, c))
    return same, other_jumps, others
