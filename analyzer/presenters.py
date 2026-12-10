"""Сборка текстов отчёта на языке текущего запроса.

В БД лежат только коды и числа (JumpReport/JumpError). Здесь они превращаются в
вывод, причины, советы и подписи — через gettext, поэтому один отчёт доступен на всех языках.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from django.utils.formats import number_format
from django.utils.translation import gettext as _

from .services import scoring
from .services.assessment.knowledge import ELEMENTS, ERRORS, explain, note_text

def phase_labels() -> dict:
    return {
        'approach': _('entry'), 'takeoff': _('take-off'), 'air': _('flight'),
        'landing': _('landing'), 'exit': _('exit'),
    }


@dataclass
class ErrorView:
    pk: int
    code: str
    title: str
    severity: str
    severity_label: str
    start: float
    end: float
    goe_reduction: int
    confidence: float
    description: str
    causes: list[str] = field(default_factory=list)
    causes_from_metrics: bool = False
    advice: list[str] = field(default_factory=list)
    low_confidence: bool = False


def error_views(report, min_conf: float) -> list[ErrorView]:
    diagnoses = set(report.metrics.get('diagnoses', []))
    out = []
    for e in report.errors.all():
        spec = ERRORS.get(e.code)
        if spec is None:
            continue
        expl = explain(e.code, diagnoses, report.metrics)
        desc = str(spec.description)
        if e.detail:
            desc += ' ' + note_text(e.detail.get('code', ''), e.detail.get('params'))
        out.append(ErrorView(
            pk=e.pk, code=e.code, title=str(spec.title), severity=e.severity,
            severity_label=e.get_severity_display(), start=e.start_time, end=e.end_time,
            goe_reduction=e.goe_reduction, confidence=e.confidence, description=desc,
            causes=expl.causes, causes_from_metrics=expl.from_metrics, advice=expl.advice,
            low_confidence=e.confidence < min_conf,
        ))
    return out


def summary(report) -> str:
    """Итоговый вывод на активном языке."""
    V = report.Verdict
    d, ex = report.recognized_jump or report.declared_jump, report.executed_jump
    if report.verdict == V.NO_JUMP:
        return _('No jump was found in the video. Other elements are listed below with their '
                 'times, without assessment.')
    bv, total, bvd = (number_format(report.base_value, 2), number_format(report.total, 2),
                      number_format(report.base_value_declared, 2))
    if report.verdict == V.PERFECT:
        return _('Jump performed perfectly. %(jump)s is fully rotated, landed on one foot with a '
                 'straight axis and the exit is held. Full base value awarded: %(bv)s.') % {
                     'jump': d, 'bv': bv}
    if report.verdict == V.ABORTED:
        return _('Jump %(jump)s was not performed: no take-off was detected. Score: 0.') % {'jump': d}
    parts = []
    if report.verdict == V.POPPED:
        parts.append(_('Popped jump: declared %(declared)s, performed %(executed)s.') % {
            'declared': d, 'executed': ex or '—'})
    if report.verdict == V.FALL:
        parts.append(_('Fall on %(jump)s.') % {'jump': ex or d})
    names = [str(ERRORS[e.code].title).lower() for e in report.errors.all()
             if e.code in ERRORS and e.code not in ('fall', 'popped', 'aborted')]
    if names:
        parts.append(_('Errors: %(list)s.') % {'list': ', '.join(names)})
    if report.verdict == V.CLEAN and not names:
        parts.append(_('Jump %(jump)s counted with no clear errors.') % {'jump': ex})
    parts.append(_('Of the base value %(bv)s (%(jump)s), %(total)s is awarded.') % {
        'bv': bvd, 'jump': d, 'total': total})
    return ' '.join(parts)


def notes(items) -> list[str]:
    return [note_text(n.get('code', ''), n.get('params')) for n in items or []]


def metric_rows(report) -> list[tuple[str, str, str]]:
    labels = {
        'air_time_s': (_('Air time'), _('s')),
        'jump_height_rel': (_('Jump height (hips)'), _('of body height')),
        'rotation_deg': (_('Rotation in the air'), '°'),
        'rotation_confidence': (_('Rotation confidence'), ''),
        'deficit_deg': (_('Missing rotation'), '°'),
        'rotation_speed_rps': (_('Rotation speed'), _('rev/s')),
        'tuck_delay_s': (_('Delay before rotation position'), _('s')),
        'air_tilt_max_deg': (_('Max axis tilt in the air'), '°'),
        'landing_foot': (_('Landing foot'), ''),
        'landing_tilt_deg': (_('Tilt on landing'), '°'),
        'landing_knee_deg': (_('Knee angle on landing'), '°'),
        'exit_hold_s': (_('Exit on one foot'), _('s')),
        'free_leg_deg': (_('Free leg extension'), '°'),
    }
    rows = []
    for key, (label, unit) in labels.items():
        val = report.metrics.get(key)
        if val is None:
            continue
        if key == 'landing_foot':
            val = {'L': _('left'), 'R': _('right')}.get(val, val)
        elif key == 'rotation_confidence':
            val = f'{float(val):.0%}'
        elif key == 'rotation_deg':
            val = _('%(deg)s (%(rev)s rev.)') % {'deg': number_format(float(val), 0),
                                                 'rev': number_format(float(val) / 360, 2)}
        elif isinstance(val, float):
            val = number_format(val, 2)
        rows.append((str(label), str(val), str(unit)))
    return rows


def jump_name(code: str) -> str:
    return scoring.jump_label(code) if code and code in scoring.BASE_VALUES else (code or '—')


def recognition_view(report) -> dict | None:
    if not report.recognized_jump:
        return None
    return {
        'jump': report.recognized_jump,
        'label': jump_name(report.recognized_jump),
        'kind': (_('toe jump') if report.recognized_jump[1:] in ('T', 'F', 'Lz')
                 else _('edge jump')),
        'confidence': round(report.recognition_confidence * 100),
        'evidence': notes(report.recognition),
        'declared': report.declared_jump,
        'mismatch': bool(report.declared_jump and report.declared_jump != report.recognized_jump),
    }


def element_views(report) -> list[dict]:
    return [{'code': e['code'], 'title': str(ELEMENTS.get(e['code'], e['code'])),
             'start': e['start'], 'end': e['end']} for e in (report.elements or [])]


# --------------------------------------------------------------------- наблюдения по фазам
from .services.assessment import observations as obs_mod  # noqa: E402
from .services.assessment.knowledge import (  # noqa: E402
    DIAGNOSES, OBSERVATION_REASONS, OBSERVATION_SOURCES, OBSERVATION_TEXTS, TIPS, _fmt)


def phase_titles() -> dict:
    return {'entry': _('Entry'), 'takeoff': _('Take-off'), 'flight': _('Rotation position'),
            'landing': _('Landing'), 'exit': _('Exit')}


def state_labels() -> dict:
    return {'evaluated': _('Evaluated'), 'poor': _('Poorly visible'), 'not_evaluated': _('Not evaluated')}


def _fmt_value(r, value) -> str:
    """Значение с единицами. Секунды — с кадрами, только если у всех видео один FPS."""
    if value is None:
        return _('No data')
    spec = obs_mod.BY_KEY[r.key]
    if spec.unit == 's':
        if r.same_fps and r.fps and r.key != 'exit.hold':
            return _('%(sec)s s (%(frames)s frames)') % {
                'sec': number_format(value, 2), 'frames': round(value * r.fps)}
        return _('%(sec)s s') % {'sec': number_format(value, 2)}
    if spec.unit == 'deg':
        return '%s°' % number_format(value, 0)
    if spec.unit == 'ratio':
        return '%s%%' % number_format(value * 100, 0)
    return number_format(value, 2)


def obs_view(r, metrics: dict | None, refs: list) -> dict:
    name, problem, check = OBSERVATION_TEXTS[r.key]
    view = {'key': r.key, 'phase': r.phase, 'state': r.state, 'state_label': state_labels()[r.state],
            'flagged': r.flagged, 'source': r.source, 'time_s': r.time_s, 'name': str(name),
            'title': str(problem) if r.flagged else str(name), 'check': str(check),
            'source_label': str(OBSERVATION_SOURCES.get(r.source, '')) if r.source else '',
            'reason': r.reason, 'explanation': ''}
    if r.state == 'poor':
        view['explanation'] = _('Poorly visible: %(reason)s.') % {
            'reason': OBSERVATION_REASONS.get(r.reason, r.reason) or _('no reason given')}
    elif r.state == 'not_evaluated':
        view['explanation'] = _('Not evaluated: %(reason)s.') % {
            'reason': OBSERVATION_REASONS.get(r.reason, r.reason) or _('no data for this attempt')}
    elif r.source == 'compare':
        ref = _fmt_value(r, r.lo) if r.lo == r.hi else '%s – %s' % (_fmt_value(r, r.lo), _fmt_value(r, r.hi))
        if r.n_refs == 1:
            view['explanation'] = _('In this attempt: %(value)s; in the selected successful attempt: %(ref)s.') % {
                'value': _fmt_value(r, r.value), 'ref': ref}
        else:
            view['explanation'] = _('In this attempt: %(value)s; in successful attempts (%(n)s): %(ref)s.') % {
                'value': _fmt_value(r, r.value), 'ref': ref, 'n': r.n_refs}
    elif r.source == 'manual':
        view['explanation'] = _('Marked manually.') + (f' {r.reason}' if r.reason else '')
    elif r.diag and metrics:
        try:
            view['explanation'] = _fmt.format(str(DIAGNOSES[r.diag].cause), **metrics)
        except (KeyError, ValueError, TypeError):
            view['explanation'] = ''
    elif r.error:
        view['explanation'] = str(ERRORS[r.error].description)
    elif r.value is not None:
        view['explanation'] = _('Measured: %(value)s.') % {'value': _fmt_value(r, r.value)}
    return view


def obs_by_phase(results, metrics, refs) -> list[dict]:
    """Фазы по порядку: сначала отмеченные проблемы, затем остальное (оценено/плохо видно/нет)."""
    titles = phase_titles()
    out = []
    for phase in obs_mod.PHASES:
        items = [obs_view(r, metrics, refs) for r in results if r.phase == phase]
        items.sort(key=lambda v: (not v['flagged'], v['state'] != 'evaluated', v['state'] != 'poor'))
        out.append({'phase': phase, 'title': titles[phase], 'items': items,
                    'n_flagged': sum(1 for v in items if v['flagged'])})
    return out


def tip_view(results, metrics, refs, recommendation=None) -> dict | None:
    """Главный совет: ручная рекомендация тренера важнее автоматики."""
    if recommendation is not None:
        return {'text': recommendation.text, 'source_label': _('Coach recommendation'),
                'time_s': recommendation.time_s}
    tip = obs_mod.main_tip(results)
    if not tip:
        return None
    if tip['code'] in TIPS:
        text = str(TIPS[tip['code']])
    else:
        name, problem, check = OBSERVATION_TEXTS[tip['key']]
        text = _('%(problem)s. Next time check: %(check)s') % {'problem': problem, 'check': str(check)[:1].lower() + str(check)[1:]}
    source = next((r.source for r in results if r.key == tip['key']), None)
    return {'text': text, 'source_label': str(OBSERVATION_SOURCES.get(source, '')), 'time_s': tip['time_s']}


def repeats_view(rep: dict) -> list[dict]:
    out = []
    for s in rep['repeating']:
        name, problem, _check = OBSERVATION_TEXTS[s['key']]
        out.append({'key': s['key'], 'title': str(problem), 'attempts': s['attempts'],
                    'text': _('%(problem)s — in %(k)s of %(n)s evaluated attempts') % {
                        'problem': problem, 'k': s['flagged'], 'n': s['evaluated']}})
    return out


def _cell(r, same_fps: bool) -> dict:
    """Ячейка сравнения: значение / «Плохо видно» (с причиной) / «Нет данных»."""
    if r is None:
        return {'text': _('No data'), 'state': 'not_evaluated'}
    if r.state == 'poor':
        reason = OBSERVATION_REASONS.get(r.reason, r.reason)
        return {'text': _('Poorly visible') + (f' — {reason}' if reason else ''), 'state': 'poor'}
    if r.value is None:
        return {'text': _('No data'), 'state': 'not_evaluated'}
    saved = r.same_fps
    r.same_fps = same_fps
    text = _fmt_value(r, r.value)
    r.same_fps = saved
    return {'text': text, 'state': 'evaluated'}


def _exit_cell(results) -> dict:
    by = {r.key: r for r in results}
    parts = []
    for key, label in (('exit.fall', _('fall')), ('exit.hand', _('hand on the ice')),
                       ('exit.free_foot', _('free foot on the ice'))):
        r = by.get(key)
        if r and r.state == 'evaluated' and r.flagged:
            parts.append(str(label))
    hold = by.get('exit.hold')
    if parts:
        return {'text': ', '.join(parts), 'state': 'evaluated'}
    if hold and hold.state == 'evaluated' and hold.value is not None:
        return {'text': _('held on one foot for %(sec)s s') % {'sec': number_format(hold.value, 2)},
                'state': 'evaluated'}
    if any(by.get(k) and by[k].state == 'evaluated' for k in ('exit.fall', 'exit.hand', 'exit.free_foot')):
        return {'text': _('clean exit'), 'state': 'evaluated'}
    return {'text': _('No data'), 'state': 'not_evaluated'}


def compare_rows(video_a, video_b, viewer=None) -> list[dict]:
    """Показатели двух попыток рядом. Кадры — только если FPS одинаковый."""
    from . import attempts
    res = []
    for v in (video_a, video_b):
        r = attempts._safe_report(v)
        res.append({x.key: x for x in attempts.observations_for(v, r, viewer=viewer)[0]})
    same_fps = bool(video_a.fps and video_b.fps and abs(video_a.fps - video_b.fps) < 0.01)
    rows = []
    for key, label in (('entry.squat_depth', _('Knee angle at the deepest point of the knee bend')),
                       ('flight.air_time', _('Air time')),
                       ('flight.tuck_timing', _('Time from take-off to the rotation position'))):
        rows.append({'label': label, 'a': _cell(res[0].get(key), same_fps),
                     'b': _cell(res[1].get(key), same_fps)})
    rows.append({'label': _('Exit result'), 'a': _exit_cell(res[0].values()),
                 'b': _exit_cell(res[1].values())})
    return rows
