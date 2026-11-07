"""База знаний: ошибки (GOE по ISU), диагнозы по метрикам, причины, советы и сообщения.

Все тексты — исходные строки на английском, обёрнутые в gettext_lazy; переводы лежат в
locale/<язык>/LC_MESSAGES/django.po. Текст вычисляется на языке текущего запроса
(в шаблоне/презентере), поэтому один и тот же отчёт показывается на любом из 9 языков.
Подстановки — в формате str.format: {air_time_s:.2f}. В переводах их сохранять как есть.
"""
from __future__ import annotations

import string
from dataclasses import dataclass, field

from django.utils.translation import gettext_lazy as _


class _LocaleFormatter(string.Formatter):
    """str.format, но дробные числа ({x:.2f}) — с разделителем активного языка (3,61 / 3.61)."""

    def format_field(self, value, spec):
        if isinstance(value, (int, float)) and not isinstance(value, bool) \
                and spec.startswith('.') and spec.endswith('f'):
            from django.utils.formats import number_format
            return number_format(value, int(spec[1:-1] or 6))
        return super().format_field(value, spec)


_fmt = _LocaleFormatter()


@dataclass(frozen=True)
class ErrorSpec:
    title: object
    severity: str           # critical | major | minor | info
    goe: int                # шаги GOE (отрицательные), 0 — не влияет на GOE
    description: object
    related_diagnoses: tuple[str, ...]   # какие метрические диагнозы объясняют эту ошибку
    typical_causes: tuple                # если метрики ничего не объяснили
    advice: tuple


ERRORS: dict[str, ErrorSpec] = {
    'fall': ErrorSpec(
        _('Fall'), 'critical', -5,
        _('The skater fell after landing: the hips dropped to the ice or the body collapsed.'),
        ('under_rotation', 'air_tilt', 'landing_tilt', 'stiff_knee', 'early_open', 'low_height'),
        (_('Severe under-rotation: landing on the toe pick or across the edge.'),
         _('Tilted axis in the air: on landing the centre of mass is not over the skating leg.'),
         _('Landing on a straight leg without absorbing the impact.')),
        (_('Practise the jump in a harness until the landing becomes stable.'),
         _('Go back to the jump with one revolution less and secure a landing held for 3 seconds.'),
         _('Off-ice: rotational jumps on the floor, freezing in the landing position.')),
    ),
    'hands_down': ErrorSpec(
        _('Both hands on the ice'), 'major', -3,
        _('On landing the skater put both hands on the ice to avoid falling.'),
        ('under_rotation', 'landing_tilt', 'air_tilt', 'stiff_knee'),
        (_('The upper body leans forward or backward on landing.'),
         _('Lack of rotation: the landing is "finished" with the upper body.')),
        (_('Landing positions on one leg with arms to the side and a straight back (3–5 seconds each).'),
         _('Strengthen the core and ankles: planks, balance work on an unstable surface.')),
    ),
    'hand_touch': ErrorSpec(
        _('Hand touch on the ice'), 'major', -2,
        _('A hand touched the ice on the exit: balance was lost.'),
        ('landing_tilt', 'under_rotation', 'stiff_knee', 'air_tilt'),
        (_('The upper body leans on the exit; the shoulders are not over the skating leg.'),
         _('The free leg is not extended back, so there is no counterweight.')),
        (_('On the exit keep the shoulders over the skating blade and look forward.'),
         _('Right after touching the ice extend the free leg back and open the arms to the side.')),
    ),
    'two_foot': ErrorSpec(
        _('Two-foot landing'), 'major', -3,
        _('The skater landed on both feet at once instead of one.'),
        ('under_rotation', 'low_height', 'late_tuck', 'early_open', 'air_tilt'),
        (_('The jump is not fully rotated in the air, so the second foot comes down to "finish" it on the ice.'),
         _('Fear of the landing, lack of confidence in balance.')),
        (_('Finish the rotation in the air: tuck right after take-off and open only on the landing.'),
         _('Practise one-foot landings on the jump with one revolution less.')),
    ),
    'step_out': ErrorSpec(
        _('Step out of landing'), 'major', -3,
        _('After landing on one foot the skater put the free foot down: the exit was not held.'),
        ('landing_tilt', 'under_rotation', 'stiff_knee', 'short_exit', 'air_tilt'),
        (_('No balance on the exit: the axis is tilted and the weight is not on the skating leg.'),
         _('Rotation continues after landing and nothing stops it.')),
        (_('Check the rotation: open the arms and the free leg the moment the blade touches the ice.'),
         _('Drill: jump, then exit into an arabesque or hold 3 seconds on one leg.')),
    ),
    'wrong_foot': ErrorSpec(
        _('Landing on the wrong foot'), 'major', -3,
        _('The jump was landed on the foot opposite to the correct one for this rotation direction.'),
        ('under_rotation', 'air_tilt', 'low_height'),
        (_('Unstable axis in the air: the skater "looks for" the ice with the nearest foot.'),
         _('Under-rotation: the landing leg does not get underneath in time.')),
        (_('Keep the crossed-leg position in the air: landing leg straight below, free leg crossed over.'),
         _('Off-ice: rotational jumps landing strictly on the right foot (for counter-clockwise rotation).')),
    ),
    'weak_landing': ErrorSpec(
        _('Unsteady landing'), 'minor', -1,
        _('The jump counts, but the exit is not clean: straight knee, leaning body or short exit.'),
        ('landing_tilt', 'stiff_knee', 'short_exit', 'free_leg'),
        (_('Not enough knee bend and upper-body control on the exit.'),),
        (_('Bend the skating knee softly as the blade touches the ice and hold the exit for at least a second.'),
         _('Free leg extended back and to the side, arms open, back straight.')),
    ),
    'under_q': ErrorSpec(
        _('Quarter short (q)'), 'minor', -1,
        _('About 1/4 revolution is missing. The base value is kept, GOE is reduced.'),
        ('low_height', 'late_tuck', 'loose_tuck', 'early_open', 'air_tilt'),
        (_('Opening up too early before the landing.'),),
        (_('Open up after the blade touches the ice, not before.'),),
    ),
    'under': ErrorSpec(
        _('Under-rotated (<)'), 'major', -2,
        _('More than 1/4 but less than 1/2 revolution is missing. The base value is 80%.'),
        ('low_height', 'late_tuck', 'loose_tuck', 'early_open', 'air_tilt', 'slow_rotation'),
        (_('Not enough height and rotation speed for the declared number of revolutions.'),),
        (_('Push off harder and get into the rotation position faster.'),
         _('Off-ice: rotational jumps fully rotated (a quarter more than required).')),
    ),
    'downgrade': ErrorSpec(
        _('Downgraded (<<)'), 'critical', -3,
        _('Half a revolution or more is missing. The jump is valued as the jump with one revolution less.'),
        ('low_height', 'late_tuck', 'loose_tuck', 'early_open', 'air_tilt', 'slow_rotation'),
        (_('The jump is not technically ready: not enough height or rotation speed for the declared revolutions.'),),
        (_('Temporarily go back to the jump with one revolution less and make the rotation position automatic.'),
         _('Work in a harness on the declared number of revolutions.')),
    ),
    'popped': ErrorSpec(
        _('Popped jump'), 'critical', 0,
        _('The skater opened up in the air and did fewer revolutions than declared. '
          'The jump with the actual number of revolutions is counted.'),
        ('low_height', 'late_tuck', 'loose_tuck', 'air_tilt', 'takeoff_tilt'),
        (_('Inaccurate take-off (edge/toe pick, timing): the skater felt the jump was not working '
           'and abandoned the rotation to avoid falling.'),
         _('Not enough entry speed, or fear.')),
        (_('Practise the entry and take-off separately: entry, take-off, jump with one revolution '
           'less and correct timing.'),
         _('Stabilise the axis at take-off: shoulders level, do not throw the free leg or arm.')),
    ),
    'aborted': ErrorSpec(
        _('Jump not performed'), 'critical', 0,
        _('No take-off was detected: the jump was abandoned on the entry (or the skater is not visible).'),
        (),
        (_('Hesitant entry, edge failure at take-off.'),),
        (_('Check the video: the skater must be fully visible, especially the feet.'),
         _('Practise the entry until the take-off is confident.')),
    ),
}


@dataclass(frozen=True)
class Diagnosis:
    """Отклонение метрики → причина + совет. В cause доступны значения метрик."""
    cause: object
    advice: object


DIAGNOSES: dict[str, Diagnosis] = {
    'under_rotation': Diagnosis(
        _('The jump is {deficit_deg:.0f}° short: the landing happens before the rotation is complete.'),
        _('Get into the rotation position right after take-off and hold it until the blade touches the ice.')),
    'low_height': Diagnosis(
        _('Too little air time: {air_time_s:.2f} s while this jump needs about {needed_air_s:.2f} s.'),
        _('Push off harder (jump up, not forward); off-ice plyometric exercises.')),
    'slow_rotation': Diagnosis(
        _('Low rotation speed: {rotation_speed_rps:.1f} rev/s.'),
        _('Tighter rotation position: arms pulled to the chest, legs crossed and straight.')),
    'late_tuck': Diagnosis(
        _('Late rotation position: arms pulled in only {tuck_delay_s:.2f} s after take-off.'),
        _('Pull the arms to the chest at take-off: every lost tenth of a second means under-rotation.')),
    'loose_tuck': Diagnosis(
        _('Loose rotation position: arms far from the rotation axis (at least {tuck_width:.2f} of body height).'),
        _('Press the fists to the chest and the elbows to the body.')),
    'early_open': Diagnosis(
        _('Opening too early: arms opened {early_open_s:.2f} s before touching the ice.'),
        _('Open up at the moment the blade touches the ice, not earlier.')),
    'air_tilt': Diagnosis(
        _('Tilted axis in the air, up to {air_tilt_max_deg:.0f}°.'),
        _('Even take-off without throwing the shoulders; exercises for a vertical axis (rotational jumps on the floor).')),
    'takeoff_tilt': Diagnosis(
        _('The axis is already tilted at take-off: {takeoff_tilt_deg:.0f}°.'),
        _('Practise the take-off: shoulders and hips over the take-off leg, eyes forward.')),
    'landing_tilt': Diagnosis(
        _('The body leans {landing_tilt_deg:.0f}° on landing: the centre of mass is not over the skating leg.'),
        _('On the exit keep the back straight and the shoulders over the skating blade.')),
    'stiff_knee': Diagnosis(
        _('Landing on an almost straight leg: knee angle {landing_knee_deg:.0f}°.'),
        _('Absorb the landing: bend the knee as the blade touches the ice (to about 120–140°).')),
    'short_exit': Diagnosis(
        _('The exit was held for only {exit_hold_s:.2f} s.'),
        _('Hold the exit on one leg for at least 1–2 seconds.')),
    'free_leg': Diagnosis(
        _('The free leg is not extended on the exit (extension {free_leg_deg:.0f}°).'),
        _('Extend the free leg back and to the side: it is the counterweight that stabilises the exit.')),
}

# Языконезависимые сообщения модели (assessment.base.Note): предупреждения, сильные
# стороны и уточнения к ошибкам. Подстановки — из Note.params.
NOTES: dict[str, object] = {
    # предупреждения
    'low_visibility': _('The skater was found in fewer than half of the frames, so the assessment is '
                        'unreliable. Film so that the skater is fully visible.'),
    'no_air_phase': _('No flight phase was found. If there is a jump in the video, check that the '
                      'skater\'s feet are visible.'),
    'rotation_unreliable': _('Rotation could not be measured reliably (confidence {confidence}%), so no '
                             'under-rotation penalty is applied. Check the rotation manually in slow motion.'),
    'perfect_unconfirmed': _('No errors were found, but the conditions for a perfect jump are not fully '
                             'confirmed (see the measurements).'),
    'slowmo_fallback': _('The GPU (RIFE) was unavailable, so the video was slowed down on the CPU: {reason}'),
    # сильные стороны / усложнения
    'arms_over_head_air': _('Arms over the head in the air (Tano/Rippon): a GOE bonus feature.'),
    'arms_over_head_exit': _('Arms over the head on the exit: a difficult exit.'),
    'long_exit': _('Long confident exit: {seconds:.1f} s with the free leg extended.'),
    # уточнения к ошибкам
    'popped_to': _('Declared {declared}, performed {executed}.'),
    'deficit': _('{deg}° of rotation is missing.'),
    'hand_left': _('Left hand touched the ice.'),
    'hand_right': _('Right hand touched the ice.'),
    'landed_left': _('Landed on the left foot instead of the right.'),
    'landed_right': _('Landed on the right foot instead of the left.'),
    'free_foot_back': _('The free foot returned to the ice almost immediately.'),
    # распознавание прыжка (recognition.py) — «почему распознан так»
    'rec_forward': _('Forward take-off (the skater travels face-first): only the Axel starts forward.'),
    'rec_toe_pick_left': _('Toe-pick assisted take-off with the left foot: a toe jump.'),
    'rec_toe_pick_right': _('Toe-pick assisted take-off with the right foot: a toe jump.'),
    'rec_edge_left': _('Take-off from the edge of the left foot without a toe pick: an edge jump.'),
    'rec_edge_right': _('Take-off from the edge of the right foot without a toe pick: an edge jump.'),
    'rec_turn_entry': _('Entry with a turn just before the take-off ({deg}°): typical of the Flip.'),
    'rec_no_turn_entry': _('Long backward glide into the take-off without a turn: typical of the Lutz.'),
    'rec_edge_unclear': _('Flip and Lutz differ by the take-off edge (inside or outside), which is hard '
                          'to see in 2D video, so they are told apart by the entry. Check manually.'),
    'rec_revolutions': _('Rotation measured in the air: {rev:.2f} revolutions.'),
    'rec_learned': _('Neural network trained on SkatingVerse competition videos: {jump} '
                     '(type {p}% sure).'),
    'rec_learned_revs': _('Number of revolutions by the neural network: {rev} ({p}% sure).'),
    'rec_rules_disagree': _('The entry and take-off rules point to {kind}: check the jump type manually.'),
    'learned_not_jump': _('The neural network does not see a jump here ({p}% sure): check the video manually.'),
    # предупреждения распознавания
    'recognition_low_confidence': _('The jump type was recognised with low confidence ({confidence}%). '
                                    'Check it manually or declare the jump when uploading.'),
    'recognition_fallback_declared': _('The jump type could not be recognised reliably ({confidence}%), '
                                       'so the declared {declared} is used.'),
    'kind_mismatch': _('Declared {declared}, but the entry and take-off look like {recognized}. '
                       'The recognised jump is scored.'),
    'revs_ambiguous': _('The jump was not declared: a jump short by half a revolution or more cannot '
                        'be told apart from a clean jump with one revolution less.'),
    'revs_from_air': _('The number of revolutions was estimated from the air time because the '
                       'rotation could not be measured.'),
}

# Элементы без оценки (elements.py): только название и интервал времени
ELEMENTS: dict[str, object] = {
    'spin': _('Spin'),
    'step_sequence': _('Step / choreographic sequence'),
    'spread_eagle': _('Spread eagle'),
    'ina_bauer': _('Ina Bauer'),
}


def note_text(code: str, params: dict | None = None) -> str:
    template = NOTES.get(code)
    if template is None:
        return code
    try:
        return _fmt.format(str(template), **(params or {}))
    except (KeyError, ValueError, IndexError):
        return str(template)


@dataclass
class Explanation:
    causes: list[str] = field(default_factory=list)
    advice: list[str] = field(default_factory=list)
    from_metrics: bool = False


def explain(code: str, diagnoses: set[str], metrics: dict) -> Explanation:
    """Причины и советы для ошибки (на активном языке): сначала из метрик, иначе — типичные."""
    spec = ERRORS[code]
    out = Explanation()
    for key in spec.related_diagnoses:
        if key in diagnoses:
            try:
                out.causes.append(_fmt.format(str(DIAGNOSES[key].cause), **metrics))
            except (KeyError, ValueError, TypeError):
                continue
            out.advice.append(str(DIAGNOSES[key].advice))
    out.from_metrics = bool(out.causes)
    if not out.causes:
        out.causes = [str(c) for c in spec.typical_causes]
    out.advice.extend(str(a) for a in spec.advice)
    out.advice = list(dict.fromkeys(out.advice))
    return out


# Наблюдения по фазам (assessment/observations.py): (название параметра, проблема, что проверить)
OBSERVATION_TEXTS: dict[str, tuple] = {
    'entry.squat_depth': (_('Knee bend before take-off'), _('Shallower knee bend than usual'),
                          _('The lowest point of the knee bend on the entry and how deep it is.')),
    'entry.squat_hold': (_('Time at the bottom of the knee bend'), _('Stayed longer at the bottom of the knee bend'),
                         _('Whether the skater pauses at the lowest point before pushing off.')),
    'entry.extension': (_('Leg extension at take-off'), _('The leg was not extended by the take-off'),
                        _('Whether the skating leg is fully extended at the moment of take-off.')),
    'takeoff.tilt': (_('Axis at take-off'), _('The axis is tilted already at take-off'),
                     _('Shoulders and hips over the take-off leg in the last frames on the ice.')),
    'takeoff.edge': (_('Take-off edge'), _('Wrong take-off edge'),
                     _('The blade edge right before the take-off, when the blade is clearly visible.')),
    'flight.air_time': (_('Air time'), _('Shorter air time'),
                        _('The entry and the take-off: speed, knee bend and push-off.')),
    'flight.tuck_timing': (_('Time from take-off to the rotation position'), _('The rotation position started later'),
                           _('The moment when the arms and legs start to come together after the take-off.')),
    'flight.tuck_hold': (_('Holding the rotation position'), _('The rotation position was not held'),
                         _('Whether the arms and legs stay together during the whole rotation.')),
    'flight.opening': (_('Opening before landing'), _('Opened up earlier before landing'),
                       _('When the arms and the free leg start to open before the landing.')),
    'flight.axis': (_('Axis in the air'), _('The axis tilted in the air'),
                    _('Which movement of the arms, legs or upper body comes right before the tilt.')),
    'landing.rotation': (_('Rotation completed on landing'), _('The rotation was not completed on landing'),
                         _('The blade direction at the first contact with the ice.')),
    'landing.turning': (_('Turning on the ice after the contact'), _('The blade was still turning at the first contact'),
                        _('Whether the rotation is finished before the blade touches the ice.')),
    'landing.knee': (_('Knee bend on landing'), _('Landing on an almost straight leg'),
                     _('How the knee bends right after the blade touches the ice.')),
    'landing.foot': (_('Landing foot'), _('Landing on the wrong foot'),
                     _('Which foot touches the ice first and holds the exit.')),
    'landing.edge': (_('Landing edge'), _('Wrong landing edge'),
                     _('The blade edge at the first contact with the ice.')),
    'exit.free_foot': (_('Free foot on the exit'), _('The free foot touched the ice on the exit'),
                       _('Balance over the skating leg right after landing.')),
    'exit.hand': (_('Hands on the exit'), _('A hand touched the ice on the exit'),
                  _('Where the upper body is relative to the skating leg on the exit.')),
    'exit.fall': (_('Exit without a fall'), _('Fall'),
                  _('The first contact with the ice and the position of the upper body.')),
    'exit.hold': (_('Holding the exit'), _('The exit was not held'),
                  _('Whether the exit arc is held on one foot with the free leg extended.')),
}

OBSERVATION_SOURCES = {
    'compare': _('Comparison with successful attempts of this skater'),
    'auto': _('Automatic, from the pose'),
    'manual': _('Manual mark'),
}

OBSERVATION_REASONS = {
    'occluded': _('the leg or arm is hidden by the body or not found by the model'),
    'pose_only': _('cannot be measured from the pose: the blade must be clearly visible'),
    'no_data': _('no data for this attempt'),
    'no_reference': _('no successful attempts of this skater on this jump to compare with'),
}

TIPS = {
    'tip_check_entry_takeoff': _('The air time is shorter than in successful attempts: review the entry '
                                 'and the take-off first.'),
    'tip_check_transition': _('The air time is close to successful attempts, but the rotation position '
                              'comes later: check the transition from the take-off to the rotation.'),
}
