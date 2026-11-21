"""Наблюдения по фазам: состояние параметра, вывод, источник и момент на видео.

Каждый параметр попытки находится в одном из трёх состояний:
  evaluated     — оценено (есть измерение или ручная отметка) → flagged: есть ли проблема;
  poor          — «плохо видно» (вручную или авто: точка закрыта телом) → в расчёты НЕ идёт;
  not_evaluated — не оценено (проект это не измеряет, нет данных или нет с чем сравнить).

Источники вывода:
  compare — сравнение с удачными попытками этого же спортсмена на том же прыжке
            (индивидуальный диапазон — без «универсальных» норм по росту и весу);
  auto    — автоматическое правило модели №2 (ошибки и диагнозы), где проект это измеряет;
  manual  — ручная отметка пользователя (важнее автоматики).

Задержки сравниваются ПО ВРЕМЕНИ (секунды исходного видео); кадры — только если у
сравниваемых видео одинаковый FPS. Чистый Python, без Django.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field

PHASES = ('entry', 'takeoff', 'flight', 'landing', 'exit')
SUCCESS_VERDICTS = ('perfect', 'clean')


@dataclass(frozen=True)
class ObsSpec:
    key: str
    phase: str
    metric: str | None = None       # 'flight.tuck_s' — путь в phases
    bad: str | None = None          # в какую сторону отклонение — проблема: 'higher' | 'lower'
    tol: float = 0.0                # допуск к диапазону удачных попыток
    tol_rel: bool = False
    diag: tuple = ()                # диагнозы модели №2, означающие проблему (без сравнения)
    errors: tuple = ()              # коды ошибок модели №2, означающие проблему
    moment: str = 'takeoff'         # где показать момент на видео
    refs_only: bool = False         # без удачных попыток не оценивается (нет «универсальной нормы»)
    manual_only: bool = False       # по позе не измеряется — только ручная отметка
    unit: str = ''                  # 's' | 'deg' | 'ratio'
    generic: tuple | None = None    # (порог, 'lt'|'gt') — правило без сравнения, если нет diag


CATALOG: list[ObsSpec] = [
    ObsSpec('entry.squat_depth', 'entry', 'entry.knee_min_deg', 'higher', 8, moment='squat',
            refs_only=True, unit='deg'),
    ObsSpec('entry.squat_hold', 'entry', 'entry.squat_s', 'higher', 0.08, moment='squat',
            refs_only=True, unit='s'),
    ObsSpec('entry.extension', 'entry', 'entry.knee_takeoff_deg', 'lower', 8, moment='takeoff',
            unit='deg', generic=(155, 'lt')),
    ObsSpec('takeoff.tilt', 'takeoff', 'takeoff.tilt_deg', 'higher', 5, diag=('takeoff_tilt',),
            moment='takeoff', unit='deg'),
    ObsSpec('takeoff.edge', 'takeoff', moment='takeoff', manual_only=True),
    ObsSpec('flight.air_time', 'flight', 'flight.air_time_s', 'lower', 0.05, tol_rel=True,
            diag=('low_height',), moment='takeoff', unit='s'),
    ObsSpec('flight.tuck_timing', 'flight', 'flight.tuck_s', 'higher', 0.06,
            diag=('late_tuck',), moment='tuck', unit='s'),
    ObsSpec('flight.tuck_hold', 'flight', 'flight.tuck_held', 'lower', 0.15,
            diag=('loose_tuck',), moment='tuck', unit='ratio'),
    ObsSpec('flight.opening', 'flight', 'flight.open_before_landing_s', 'higher', 0.06,
            diag=('early_open',), moment='open', unit='s'),
    ObsSpec('flight.axis', 'flight', 'flight.tilt_max_deg', 'higher', 8, diag=('air_tilt',),
            moment='tilt', unit='deg'),
    ObsSpec('landing.rotation', 'landing', 'landing.deficit_deg', 'higher', 45,
            errors=('under_q', 'under', 'downgrade'), moment='contact', unit='deg'),
    ObsSpec('landing.turning', 'landing', 'landing.rotation_after_contact_deg', 'higher', 45,
            moment='contact', refs_only=True, unit='deg'),
    ObsSpec('landing.knee', 'landing', 'landing.knee_min_deg', 'higher', 10,
            diag=('stiff_knee',), moment='contact', unit='deg'),
    ObsSpec('landing.foot', 'landing', errors=('wrong_foot',), moment='contact'),
    ObsSpec('landing.edge', 'landing', moment='contact', manual_only=True),
    ObsSpec('exit.free_foot', 'exit', errors=('step_out', 'two_foot'), moment='error'),
    ObsSpec('exit.hand', 'exit', errors=('hand_touch', 'hands_down'), moment='error'),
    ObsSpec('exit.fall', 'exit', errors=('fall',), moment='error'),
    ObsSpec('exit.hold', 'exit', 'exit.hold_s', 'lower', 0.3, diag=('short_exit',),
            moment='exit', unit='s'),
]
BY_KEY = {o.key: o for o in CATALOG}


@dataclass
class Attempt:
    """Всё, что нужно для оценки попытки (без Django)."""
    id: int
    phases: dict | None                       # JumpReport.metrics['phases'] (у старых — None)
    diagnoses: list[str] = field(default_factory=list)
    errors: list[tuple[str, float, float]] = field(default_factory=list)   # (код, начало, конец)
    has_report: bool = True
    fps: float | None = None
    manual: dict = field(default_factory=dict)  # key → {'state','flagged','reason','time_s'}


@dataclass
class ObsResult:
    key: str
    phase: str
    state: str                    # evaluated | poor | not_evaluated
    flagged: bool | None = None
    source: str | None = None     # compare | auto | manual
    value: float | None = None
    lo: float | None = None
    hi: float | None = None
    n_refs: int = 0
    same_fps: bool = False        # у всех сравниваемых видео тот же FPS → можно говорить о кадрах
    fps: float | None = None
    time_s: float | None = None   # момент на видео (секунды исходного видео)
    reason: str = ''              # причина «плохо видно» / «не оценено»
    diag: str | None = None       # какой диагноз сработал (для текста причины)
    error: str | None = None      # какой код ошибки сработал

    def to_dict(self):
        return asdict(self)


def _get(phases: dict | None, path: str):
    if not phases or not path:
        return None
    ph, m = path.split('.', 1)
    return (phases.get(ph) or {}).get(m)


def _moment(spec: ObsSpec, a: Attempt) -> float | None:
    ph, fps = a.phases or {}, (a.phases or {}).get('fps') or a.fps
    if spec.moment == 'error':
        hit = next((e for e in a.errors if e[0] in spec.errors), None)
        return hit[1] if hit else None
    if not fps or not ph:
        return None
    fl, en, ld = ph.get('flight') or {}, ph.get('entry') or {}, ph.get('landing') or {}
    first, contact = fl.get('first_air_frame'), ld.get('contact_frame')
    frame = {
        'squat': en.get('knee_min_frame'),
        'takeoff': first,
        'tuck': first + fl['tuck_frames'] if first is not None and fl.get('tuck_frames') is not None else first,
        'open': contact - fl['open_frames_before_landing']
        if contact is not None and fl.get('open_frames_before_landing') is not None else contact,
        'tilt': first + fl['tilt_onset_rel'] if first is not None and fl.get('tilt_onset_rel') is not None else first,
        'contact': contact,
        'exit': contact + round(0.3 * fps) if contact is not None else None,
    }.get(spec.moment)
    return round(frame / fps, 3) if frame is not None else None


def _ref_usable(ref: Attempt, spec: ObsSpec) -> bool:
    """Удачная попытка годится как образец для параметра, только если он там не «плохо виден»."""
    m = ref.manual.get(spec.key) or {}
    if m.get('state') in ('poor', 'not_evaluated'):
        return False
    und = ((ref.phases or {}).get('undetermined') or {})
    base = (spec.metric or '').removesuffix('_s')
    return not any(k.startswith(base) and v == 'occluded' for k, v in und.items())


def evaluate(attempt: Attempt, refs: list[Attempt]) -> list[ObsResult]:
    """Наблюдения попытки. refs — удачные попытки того же спортсмена на том же прыжке."""
    out = []
    und = ((attempt.phases or {}).get('undetermined') or {})
    codes = {e[0] for e in attempt.errors}
    fps = (attempt.phases or {}).get('fps') or attempt.fps
    for spec in CATALOG:
        r = ObsResult(spec.key, spec.phase, 'not_evaluated', fps=fps)
        r.time_s = _moment(spec, attempt)
        manual = attempt.manual.get(spec.key) or {}
        if manual.get('time_s') is not None:
            r.time_s = manual['time_s']
        out.append(r)
        # 1) ручная отметка важнее автоматики
        if manual.get('state') == 'poor':
            r.state, r.reason = 'poor', manual.get('reason', '')
            continue
        if manual.get('state') == 'not_evaluated':
            r.reason = manual.get('reason', '')
            continue
        if manual.get('flagged') is not None:
            r.state, r.flagged, r.source = 'evaluated', bool(manual['flagged']), 'manual'
            r.reason = manual.get('reason', '')
            r.value = _get(attempt.phases, spec.metric)
            continue
        if spec.manual_only or not attempt.has_report:
            r.reason = 'pose_only' if spec.manual_only else 'no_data'
            continue
        # 2) ошибки модели №2 (падение, касание, выход, недокрут…)
        if spec.errors and attempt.phases is None:
            r.state, r.source, r.flagged = 'evaluated', 'auto', bool(codes & set(spec.errors))
            r.error = next((c for c in spec.errors if c in codes), None)
            continue
        if spec.metric is None:
            r.state, r.source, r.flagged = 'evaluated', 'auto', bool(codes & set(spec.errors))
            r.error = next((c for c in spec.errors if c in codes), None)
            continue
        value = _get(attempt.phases, spec.metric)
        if value is None:
            base = spec.metric.removesuffix('_s')       # flight.tuck_s ↔ flight.tuck_frames
            if any(k.startswith(base) and v == 'occluded' for k, v in und.items()):
                r.state, r.reason = 'poor', 'occluded'
            else:
                r.reason = 'no_data'
            continue
        r.value = float(value)
        # 3) сравнение с удачными попытками этого спортсмена
        usable = [x for x in refs if x.id != attempt.id and _ref_usable(x, spec)]
        vals, fpss = [], set()
        for x in usable:
            v = _get(x.phases, spec.metric)
            if v is not None:
                vals.append(float(v))
                fpss.add((x.phases or {}).get('fps') or x.fps)
        if vals:
            lo, hi = min(vals), max(vals)
            t_lo = abs(lo) * spec.tol if spec.tol_rel else spec.tol
            t_hi = abs(hi) * spec.tol if spec.tol_rel else spec.tol
            worse = (r.value > hi + t_hi) if spec.bad == 'higher' else (r.value < lo - t_lo)
            r.state, r.source, r.flagged = 'evaluated', 'compare', bool(worse)
            r.lo, r.hi, r.n_refs = round(lo, 3), round(hi, 3), len(vals)
            r.same_fps = bool(fps) and fpss == {fps}
            continue
        if spec.refs_only:
            r.reason = 'no_reference'
            continue
        # 4) правило модели №2 без сравнения
        r.state, r.source = 'evaluated', 'auto'
        r.diag = next((d for d in spec.diag if d in attempt.diagnoses), None)
        r.error = next((c for c in spec.errors if c in codes), None)
        flagged = bool(r.diag or r.error)
        if not flagged and spec.generic:
            limit, op = spec.generic
            flagged = r.value < limit if op == 'lt' else r.value > limit
        r.flagged = flagged
    return out


def main_tip(results: list[ObsResult]) -> dict | None:
    """Один главный совет для следующей попытки (по правилам методики)."""
    by = {r.key: r for r in results}
    air, tuck = by.get('flight.air_time'), by.get('flight.tuck_timing')
    if air and air.state == 'evaluated' and air.flagged:
        return {'code': 'tip_check_entry_takeoff', 'key': 'flight.air_time', 'time_s': air.time_s}
    if tuck and tuck.state == 'evaluated' and tuck.flagged and air and air.state == 'evaluated':
        return {'code': 'tip_check_transition', 'key': 'flight.tuck_timing', 'time_s': tuck.time_s}
    flagged = [r for r in results if r.state == 'evaluated' and r.flagged]
    if not flagged:
        return None
    # раньше по ходу прыжка — важнее: ошибка часто начинается раньше, чем становится заметной
    first = min(flagged, key=lambda r: (PHASES.index(r.phase), r.source != 'compare'))
    return {'code': 'tip_check', 'key': first.key, 'time_s': first.time_s}


def repeats(attempts: list[tuple[Attempt, list[ObsResult]]], min_evaluated: int = 3) -> dict:
    """«Что повторяется»: по каждому параметру — в скольких оценённых попытках отмечена
    проблема. Попытки, где параметр не оценён или плохо виден, в расчёт не идут."""
    stats: dict[str, dict] = {}
    for att, results in attempts:
        for r in results:
            if r.state != 'evaluated' or r.flagged is None:
                continue
            s = stats.setdefault(r.key, {'key': r.key, 'phase': r.phase, 'evaluated': 0,
                                         'flagged': 0, 'attempts': []})
            s['evaluated'] += 1
            if r.flagged:
                s['flagged'] += 1
                s['attempts'].append(att.id)
    enough = [s for s in stats.values() if s['evaluated'] >= min_evaluated and s['flagged'] >= 2]
    enough.sort(key=lambda s: (-s['flagged'] / s['evaluated'], PHASES.index(s['phase'])))
    return {'repeating': enough, 'enough_data': any(s['evaluated'] >= min_evaluated
                                                    for s in stats.values())}
