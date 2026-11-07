"""ИИ-модель №2 (baseline) — эвристическая оценка прыжка по ключевым точкам.

Модель не пишет текст: только коды (ошибки, Note) и числа — тексты на нужном языке
собирает analyzer/presenters.py из knowledge.py.

Это стартовая реализация контракта JumpAssessor. Её задача — давать осмысленный отчёт
и разметку, пока не обучена нейросетевая модель. Пороги — в settings.ANALYZER.
"""
from __future__ import annotations

import logging

import numpy as np

from .. import scoring
from . import learned
from .base import Assessment, DetectedError, JumpContext, Note, PoseSequence
from dataclasses import replace

from . import elements as elements_mod
from . import phases as phases_mod
from .cleanup import fix_left_right
from .features import Features, compute, segments
from .recognition import intended_revolutions, recognize, revolutions_from_air

log = logging.getLogger(__name__)

DEFAULTS = {
    'ICE_WINDOW_S': 1.5,
    'AIR_MIN_ELEVATION': 0.15,
    'AIR_PEAK_FRACTION': 0.4,
    'AIR_MIN_DURATION_S': 0.15,
    'LANDING_WINDOW_S': 1.5,
    'FOOT_ON_ICE_ELEVATION': 0.06,
    'HAND_ON_ICE_ELEVATION': 0.12,
    'FALL_HIP_ELEVATION': 0.35,
    'FALL_TILT_DEG': 60.0,
    'STEP_OUT_MIN_S': 0.12,
    'STEP_OUT_MAX_S': 0.6,
    'WEAK_LANDING_TILT_DEG': 20.0,
    'WEAK_LANDING_KNEE_DEG': 165.0,
    'PERFECT_MAX_TILT_DEG': 12.0,
    'PERFECT_MIN_EXIT_HOLD_S': 0.8,
    'WEAK_EXIT_HOLD_S': 0.5,
    'MIN_ROTATION_CONFIDENCE': 0.6,
    'ROTATION_THRESHOLDS': {'q': 80, 'under': 100, 'downgrade': 180, 'popped': 270},
    'RECOGNITION_MIN_CONFIDENCE': 0.5,
    'MAX_TORSO_TWIST_DEG': 70.0,     # скрутка плеч относительно таза больше — путаница сторон
    'RECOGNITION_FORWARD': 0.35,
    'RECOGNITION_TOE_SEPARATION': 0.25,
    'RECOGNITION_TURN_DEG': 100.0,
    'LEARNED_RECOGNITION': True,
    'LEARNED_MODEL_PATH': None,      # None → ml_models/jump_classifier.onnx
    'LEARNED_MIN_CONFIDENCE': 0.6,
    **elements_mod.DEFAULTS,
}

# Минимум времени полёта на оборот (быстрое вращение ~6–7 об/с) — для проверки «на здравый смысл»
MIN_AIR_PER_REV_S = 0.14
# Ориентир нужного времени полёта: ~0.1 с на толчок/выезд + ~0.16 с на оборот
NEEDED_AIR_BASE_S, NEEDED_AIR_PER_REV_S = 0.10, 0.16


def _settings() -> dict:
    conf = dict(DEFAULTS)
    try:
        from django.conf import settings
        conf.update(getattr(settings, 'ANALYZER', {}))
    except Exception:
        pass
    return conf


class RuleBasedAssessor:
    name = 'rule-based-v1'

    def __init__(self, **overrides):
        self.c = {**_settings(), **overrides}

    # ------------------------------------------------------------------ helpers
    def _find_air(self, f: Features) -> tuple[int, int] | None:
        """Полёт — самый выраженный «горб» высоты нижней стопы (обе ноги в воздухе).

        Порог относительный (доля пика), т.к. абсолютная высота над льдом в 2D плывёт
        из-за перспективы и движения камеры.
        """
        lowest = np.where(f.visible, f.foot_elev.min(axis=1), 0.0)
        peak = float(lowest.max())
        if peak < self.c['AIR_MIN_ELEVATION']:
            return None
        thr = max(self.c['AIR_MIN_ELEVATION'] * 0.5, self.c['AIR_PEAK_FRACTION'] * peak)
        segs = [(a, b) for a, b in segments(lowest > thr)
                if (b - a) * f.dt >= self.c['AIR_MIN_DURATION_S']]
        if not segs:
            return None
        return max(segs, key=lambda s: float(lowest[s[0]:s[1]].sum()))

    def _takeoff(self, f: Features, a: int) -> int:
        """Симметрично касанию: последний минимум высоты нижней стопы за 0.15 с до порога."""
        lowest = f.foot_elev.min(axis=1)
        start = max(0, a - f.frames(0.15))
        if a <= start:
            return a
        seg = lowest[start:a + 1]
        return start + int(len(seg) - 1 - np.argmin(seg[::-1]))

    def _touchdown(self, f: Features, a: int, b: int) -> int:
        """Конец полёта — ПЕРВЫЙ кадр касания льда коньком (exclusive: кадр касания = b − 1).

        Недокрут по правилам ISU определяется положением конька в момент касания льда, а не
        вращением в полёте и не после него: всё, что спортсмен довернул уже на льду, в обороты
        прыжка не входит («доворот на льду» считается отдельно в phases.py).
        Граница по доле пика лежит чуть раньше касания, поэтому ищем в окне [пик полёта …
        b + 0.15 с] первый кадр, где нижняя стопа опустилась до уровня льда (минимум окна +
        допуск FOOT_ON_ICE_ELEVATION / 2). Не «самый низкий» кадр: стопа уже на льду ещё
        «оседает» несколько кадров, а корпус тем временем доворачивается."""
        lowest = f.foot_elev.min(axis=1)
        stop = min(len(lowest), b + f.frames(0.15))
        peak = a + int(np.argmax(lowest[a:b])) if b > a else a
        start = max(peak, b - f.frames(0.1))
        if stop <= start:
            return b
        win = lowest[start:stop]
        ice = float(np.nanmin(win)) + self.c['FOOT_ON_ICE_ELEVATION'] / 2
        hits = np.flatnonzero(win <= ice)
        return start + int(hits[0]) + 1 if len(hits) else b

    def _rotation(self, f: Features, a: int, b: int) -> tuple[float, float]:
        deg = float(abs(f.rotation[b - 1] - f.rotation[a]))
        vis = float(f.visible[a:b].mean())
        # Скачки > 60° за кадр — признак путаницы левой/правой стороны у 2D-модели
        jumps = float((f.rotation_jumps[a:b] > 60).mean())
        frames_per_rev = (b - a) / max(deg / 360, 1e-3)
        sampling = 1.0 if frames_per_rev >= 12 else frames_per_rev / 12  # мало кадров на оборот
        conf = max(0.0, min(1.0, vis * (1 - 3 * jumps) * sampling))
        return deg, conf

    # ------------------------------------------------------------------ main
    def assess(self, pose: PoseSequence, ctx: JumpContext) -> Assessment:
        c = self.c
        # Корпус не может скручиваться «бантиком»: исправляем путаницу левой/правой стороны
        pose, lr = fix_left_right(pose, c['MAX_TORSO_TWIST_DEG'])
        f = compute(pose, c['ICE_WINDOW_S'])
        res = Assessment(jump_detected=False, executed_jump=None, rotation_mark=None,
                         rotation_deg=None, rotation_confidence=0.0, takeoff_time=None,
                         landing_time=None, model_name=self.name)
        res.series = {
            't': f.t.round(4).tolist(),
            'hip_elev': np.nan_to_num(f.hip_elev).round(3).tolist(),
            'foot_elev_l': np.nan_to_num(f.foot_elev[:, 0]).round(3).tolist(),
            'foot_elev_r': np.nan_to_num(f.foot_elev[:, 1]).round(3).tolist(),
            'tilt': np.nan_to_num(f.tilt).round(1).tolist(),
            'rotation': np.nan_to_num(f.rotation - f.rotation[0]).round(1).tolist(),
        }
        if f.visible.mean() < 0.5:
            res.warnings.append(Note('low_visibility'))

        air = self._find_air(f)
        if air is None:
            res.elements = elements_mod.detect(f, conf=c)
            if ctx.declared_jump:
                # прыжок заявлен, но отрыва нет — брошен на заходе
                res.errors.append(DetectedError('aborted', 0.0, float(f.t[-1]), confidence=0.5))
                res.warnings.append(Note('no_air_phase'))
            return res

        a, b = air
        a, b = self._takeoff(f, a), self._touchdown(f, a, b)
        t_off, t_land = float(f.t[a]), float(f.t[b - 1])
        # Элементы без оценки — вне прыжка (заход, полёт, выезд не трогаем)
        res.elements = elements_mod.detect(
            f, exclude=[(t_off - 1.3, t_land + c['LANDING_WINDOW_S'])], conf=c)
        res.jump_detected = True
        res.takeoff_time, res.landing_time = t_off, t_land
        land_end = min(len(f.t) - 1, b + f.frames(c['LANDING_WINDOW_S']))
        res.phases = {
            'approach': (0.0, max(0.0, t_off - 0.15)),
            'takeoff': (max(0.0, t_off - 0.15), t_off),
            'air': (t_off, t_land),
            'landing': (t_land, min(float(f.t[land_end]), t_land + 0.3)),
            'exit': (min(float(f.t[land_end]), t_land + 0.3), float(f.t[land_end])),
        }

        m: dict = {}
        diag: set[str] = set()
        m['air_time_s'] = round(t_land - t_off, 3)
        m['jump_height_rel'] = round(float(f.hip_elev[a:b].max() - f.hip_elev[max(0, a - f.frames(0.3)):a].mean()), 3)
        m['air_tilt_max_deg'] = round(float(f.tilt[a:b].max()), 1)
        m['takeoff_tilt_deg'] = round(float(f.tilt[a]), 1)

        # --- вращение и распознавание прыжка ----------------------------------
        deg, conf = self._rotation(f, a, b)
        res.rotation_deg, res.rotation_confidence = round(deg, 1), round(conf, 2)
        m['rotation_deg'] = round(deg, 1)
        m['rotation_confidence'] = round(conf, 2)
        m['rotation_speed_rps'] = round(deg / 360 / max(m['air_time_s'], 1e-3), 2)
        rotation_trusted = conf >= c['MIN_ROTATION_CONFIDENCE']
        ctx = self._direction(f, a, b, land_end, ctx, rotation_trusted, res)
        declared = self._target_jump(pose, f, a, ctx, deg, rotation_trusted, m, res)
        need_deg = scoring.revolutions(declared) * 360
        m['needed_air_s'] = round(NEEDED_AIR_BASE_S + NEEDED_AIR_PER_REV_S * scoring.revolutions(declared), 2)
        if m['air_time_s'] < m['needed_air_s']:
            diag.add('low_height')

        # Группировка: когда руки впервые прижаты к оси
        arms = f.arm_width[a:b]
        m['tuck_width'] = round(float(arms.min()), 3)
        tucked = np.flatnonzero(arms < 0.15)
        m['tuck_delay_s'] = round(float(tucked[0] * f.dt), 3) if len(tucked) else None
        if m['tuck_delay_s'] is None or m['tuck_delay_s'] > 0.12:
            if scoring.revolutions(declared) >= 2:
                diag.add('late_tuck')
        if m['tuck_width'] > 0.2 and scoring.revolutions(declared) >= 2:
            diag.add('loose_tuck')
        if len(tucked):
            opened = np.flatnonzero(arms[tucked[0]:] > 0.25)
            if len(opened):
                early = (b - a - tucked[0] - opened[0]) * f.dt
                m['early_open_s'] = round(float(early), 3)
                if early > 0.08:
                    diag.add('early_open')
        if m['air_tilt_max_deg'] > 20:
            diag.add('air_tilt')
        if m['takeoff_tilt_deg'] > 15:
            diag.add('takeoff_tilt')

        th = c['ROTATION_THRESHOLDS']
        executed: str | None = declared
        max_revs_by_air = m['air_time_s'] / MIN_AIR_PER_REV_S
        if rotation_trusted:
            deficit = need_deg - deg
            while executed and deficit >= th['popped']:
                executed = scoring.lower_jump(executed)
                deficit -= 360
        else:
            # Вращение не измерено — проверяем хотя бы по времени полёта
            deficit = 0.0
            m['deficit_deg'] = None
            while executed and scoring.revolutions(executed) - 0.75 > max_revs_by_air:
                executed = scoring.lower_jump(executed)
            res.warnings.append(Note('rotation_unreliable', {'confidence': round(conf * 100)}))
        if rotation_trusted:
            m['deficit_deg'] = round(max(0.0, deficit), 1)
        if executed != declared:
            res.errors.append(DetectedError(
                'popped', t_off, t_land, confidence=0.8 if rotation_trusted else 0.6,
                detail=Note('popped_to', {'declared': declared, 'executed': executed or '—'})))
        res.executed_jump = executed

        if executed and rotation_trusted:
            mark = None
            if deficit >= th['downgrade']:
                mark, code = '<<', 'downgrade'
            elif deficit >= th['under']:
                mark, code = '<', 'under'
            elif deficit >= th['q']:
                mark, code = 'q', 'under_q'
            if mark:
                diag.add('under_rotation')
                if m['rotation_speed_rps'] < 3.5 and scoring.revolutions(executed) >= 2:
                    diag.add('slow_rotation')
                res.rotation_mark = mark
                res.errors.append(DetectedError(code, max(t_off, t_land - 0.15), t_land + 0.1,
                                                confidence=conf,
                                                detail=Note('deficit', {'deg': round(deficit)})))

        # --- приземление и выезд ---------------------------------------------
        self._landing(f, a, b, land_end, ctx, m, diag, res)

        # --- покадровый разбор по фазам (кадры исходного видео) ----------------
        kind = res.recognized_kind or (declared[1:] if declared else 'T')
        skating = 'LR'.index(m.get('rec_skating_foot', 'L'))
        support = 'LR'.index(m['landing_foot'])
        ph = phases_mod.analyse(f, a, b, land_end, kind, skating, support, m.get('deficit_deg'))
        codes = {e.code for e in res.errors}
        ph['exit'] = {
            'hold_s': m['exit_hold_s'],
            'free_leg_deg': m['free_leg_deg'],
            'free_foot_touch': bool(codes & {'step_out', 'two_foot'}),
            'hand_touch': bool(codes & {'hand_touch', 'hands_down'}),
            'fall': 'fall' in codes,
        }
        m['phases'] = ph
        m['lr_fixed_frames'] = lr.frames_fixed

        # Причины ошибок, выведенные из метрик, кладём прямо в ошибки
        res.metrics = m
        res.metrics['diagnoses'] = sorted(diag)
        return res

    def _support_foot(self, f: Features, b: int, end: int) -> int:
        """Нога приземления (0 L / 1 R) — та, что остаётся внизу через 0.15–0.6 с после касания."""
        land = b - 1
        sl = slice(min(end - 1, land + f.frames(0.15)), max(land + 1, min(end, land + f.frames(0.6))))
        return int(np.argmin(f.foot_elev[sl].mean(axis=0)))

    def _direction(self, f: Features, a: int, b: int, end: int, ctx: JumpContext,
                   rotation_trusted: bool, res: Assessment) -> JumpContext:
        """Направление вращения: из формы или автоматически — по знаку вращения в воздухе
        (+ — против часовой), а если вращение не измерено — по ноге приземления."""
        direction = ctx.rotation_direction
        if direction not in ('ccw', 'cw'):
            if rotation_trusted:
                direction = 'ccw' if f.rotation[b - 1] - f.rotation[a] > 0 else 'cw'
                res.recognition.append(Note(f'direction_auto_{direction}'))
            else:
                direction = 'ccw' if self._support_foot(f, b, end) == 1 else 'cw'
                res.recognition.append(Note(f'direction_from_foot_{direction}'))
        res.rotation_direction = direction
        return replace(ctx, rotation_direction=direction)

    def _learned(self, pose: PoseSequence, f: Features, a: int, m: dict,
                 res: Assessment) -> 'learned.Prediction | None':
        """Предсказание нейросети, если она есть и уверена в виде прыжка; иначе None."""
        c = self.c
        if not learned.available(c):
            return None
        try:
            lp = learned.predict(learned.sequence(pose, f, a), c)
        except Exception:  # noqa: BLE001 — сбой нейросети не должен ронять анализ
            log.exception('learned recognition failed')
            return None
        m['learned'] = {'model': learned.model_info(c).get('name', ''), 'kind': lp.kind,
                        'kind_p': round(lp.kind_p, 3), 'revs': lp.revs, 'revs_p': round(lp.revs_p, 3),
                        'probs': lp.kind_probs}
        if lp.kind == 'none':
            if lp.kind_p >= c['LEARNED_MIN_CONFIDENCE']:
                res.warnings.append(Note('learned_not_jump', {'p': round(lp.kind_p * 100)}))
            return None
        return lp if lp.kind_p >= c['LEARNED_MIN_CONFIDENCE'] else None

    def _target_jump(self, pose: PoseSequence, f: Features, a: int, ctx: JumpContext, deg: float,
                     rotation_trusted: bool, m: dict, res: Assessment) -> str:
        """Какой прыжок пытались выполнить: тип — по заходу/толчку (recognition.py),
        обороты — из заявки или по измеренному вращению. Базовая стоимость — по нему."""
        c = self.c
        rec = recognize(f, a, ctx.rotation_direction, c)
        m.update({f'rec_{k}': v for k, v in rec.metrics.items()})
        # Нейросеть (SkatingVerse) важнее правил, если уверена; правила — запасной путь
        lp = self._learned(pose, f, a, m, res)
        if lp is not None:
            res.recognized_kind, res.recognition_confidence = lp.kind, round(lp.kind_p, 2)
            res.recognition = res.recognition + [
                Note('rec_learned', {'jump': lp.jump, 'p': round(lp.kind_p * 100)})]
            if rec.kind != lp.kind:
                res.recognition.append(Note('rec_rules_disagree', {'kind': rec.kind}))
        else:
            res.recognized_kind, res.recognition_confidence = rec.kind, rec.confidence
            res.recognition = res.recognition + rec.evidence
        kind_conf = res.recognition_confidence
        declared = ctx.declared_jump or ''
        d_kind = declared[1:] if declared else None
        confident = kind_conf >= c['RECOGNITION_MIN_CONFIDENCE']

        if confident or not d_kind:
            kind = res.recognized_kind
            if not confident:
                res.warnings.append(Note('recognition_low_confidence',
                                         {'confidence': round(kind_conf * 100)}))
        else:
            kind = d_kind
            res.warnings.append(Note('recognition_fallback_declared',
                                     {'confidence': round(kind_conf * 100),
                                      'declared': declared}))

        if d_kind and kind == d_kind:
            revs = int(declared[0])
        elif lp is not None and kind == lp.kind and lp.revs_p >= c['LEARNED_MIN_CONFIDENCE']:
            revs = lp.revs
            res.recognition.append(Note('rec_learned_revs', {'rev': lp.revs, 'p': round(lp.revs_p * 100)}))
        elif rotation_trusted:
            revs = intended_revolutions(kind, deg)
        else:
            revs = int(declared[0]) if declared else revolutions_from_air(kind, m['air_time_s'])
            if not declared:
                res.warnings.append(Note('revs_from_air'))
        target = f'{revs}{kind}'
        if d_kind and kind != d_kind:
            res.warnings.append(Note('kind_mismatch', {'declared': declared, 'recognized': target}))
        if not declared:
            res.warnings.append(Note('revs_ambiguous'))
        res.recognition.append(Note('rec_revolutions', {'rev': round(deg / 360, 2)}))
        res.target_jump = target
        return target

    def _landing(self, f: Features, a: int, b: int, end: int, ctx: JumpContext, m: dict,
                 diag: set[str], res: Assessment) -> None:
        c = self.c
        land = b - 1  # кадр касания льда
        t = f.t
        win = slice(land, end)
        # Опорная нога — та, что остаётся внизу на выезде (0.15–0.6 с после касания).
        # Первые ~0.15 с ноги ещё рядом (выход из скрещенной позиции), их не используем.
        support = slice(min(end - 1, land + f.frames(0.15)), max(land + 1, min(end, land + f.frames(0.6))))
        elev = f.foot_elev[support].mean(axis=0)
        foot_idx = int(np.argmin(elev))   # 0 = L, 1 = R
        free_idx = 1 - foot_idx
        separation = float(abs(elev[0] - elev[1]))
        m['landing_foot'] = 'L' if foot_idx == 0 else 'R'
        # «Пол» на выезде — минимум нижней стопы в окне приземления (дрейф перспективы мал)
        floor = float(f.foot_elev[win].min()) if end > land else 0.0
        near_ice = (f.foot_elev - floor) < 2 * c['FOOT_ON_ICE_ELEVATION']
        same_level = np.abs(f.foot_elev[:, 0] - f.foot_elev[:, 1]) < c['FOOT_ON_ICE_ELEVATION']
        both_down = near_ice.all(axis=1) & same_level
        free_up = (f.foot_elev[:, free_idx] - f.foot_elev[:, foot_idx]) > 2.5 * c['FOOT_ON_ICE_ELEVATION']

        # Падение
        # Падение: таз опустился ниже доли «стоячей» высоты таза перед прыжком
        stand = float(np.median(f.hip_elev[max(0, a - f.frames(1.0)):max(1, a - f.frames(0.3))]))
        low_hip = segments(f.hip_elev[win] < c['FALL_HIP_ELEVATION'] * max(stand, 0.5))
        big_tilt = segments(f.tilt[win] > c['FALL_TILT_DEG'])
        fall = [(s, e) for s, e in low_hip if (e - s) * f.dt >= 0.1] + \
               [(s, e) for s, e in big_tilt if (e - s) * f.dt >= 0.15]
        if fall:
            s = min(s for s, _ in fall)
            res.errors.append(DetectedError('fall', float(t[land + s]) - 0.1,
                                            float(t[min(end, land + s + f.frames(0.6))]),
                                            confidence=0.8))

        # Касание рукой
        hands = f.wrist_elev[win] < c['HAND_ON_ICE_ELEVATION']
        touch_l = [x for x in segments(hands[:, 0]) if (x[1] - x[0]) * f.dt >= 0.05]
        touch_r = [x for x in segments(hands[:, 1]) if (x[1] - x[0]) * f.dt >= 0.05]
        if (touch_l or touch_r) and not fall:
            segs = touch_l + touch_r
            s0 = min(s for s, _ in segs)
            e0 = max(e for _, e in segs)
            code = 'hands_down' if touch_l and touch_r else 'hand_touch'
            res.errors.append(DetectedError(code, float(t[land + s0]) - 0.1,
                                            float(t[min(end, land + e0)]) + 0.1, confidence=0.7,
                                            detail=None if code == 'hands_down' else
                                            Note('hand_left' if touch_l else 'hand_right')))

        # Нога приземления
        if m['landing_foot'] != ctx.expected_landing_foot and not fall:
            # 2D-модели путают левую/правую сторону, особенно спиной к камере
            conf = round(min(0.8, 0.4 + separation), 2)
            res.errors.append(DetectedError(
                'wrong_foot', float(t[land]) - 0.1, float(t[land]) + 0.3, confidence=conf,
                detail=Note('landed_left' if foot_idx == 0 else 'landed_right')))

        # Две ноги / выход
        # Две ноги: обе стопы на одном уровне у льда ≥ STEP_OUT_MIN_S в первые 0.4 с
        early = slice(land, min(end, land + f.frames(0.4)))
        two_foot = any((e - s) * f.dt >= c['STEP_OUT_MIN_S'] for s, e in segments(both_down[early]))
        # Выезд: свободная нога поднялась → сколько держится, пока не вернётся на лёд
        lifted = np.flatnonzero(free_up[win])
        if len(lifted) and lifted[0] * f.dt <= 0.4:
            back = [(s, e) for s, e in segments(~free_up[land + lifted[0]:end])
                    if (e - s) * f.dt >= c['STEP_OUT_MIN_S']]
            hold_end = lifted[0] + (back[0][0] if back else end - land - lifted[0])
        else:
            back, hold_end = [], 0
        m['exit_hold_s'] = round(float(hold_end * f.dt), 3)
        if two_foot and not fall:
            res.errors.append(DetectedError('two_foot', float(t[land]) - 0.1,
                                            float(t[land]) + 0.4, confidence=0.7))
        elif not fall and (not len(lifted) or lifted[0] * f.dt > 0.4 or
                           (back and hold_end * f.dt < c['STEP_OUT_MAX_S'])):
            s = land + (hold_end if back else 0)
            res.errors.append(DetectedError('step_out', float(t[s]) - 0.15, float(t[s]) + 0.35,
                                            confidence=0.6,
                                            detail=Note('free_foot_back')))

        # Качество выезда
        after = slice(land, max(land + 1, min(end, land + f.frames(0.25))))
        m['landing_tilt_deg'] = round(float(f.tilt[after].mean()), 1)
        m['landing_knee_deg'] = round(float(f.knee[after, foot_idx].min()), 1)
        exit_slice = slice(min(end, land + f.frames(0.3)), min(end, land + f.frames(0.8)))
        free_deg = f.free_leg[exit_slice, free_idx]
        m['free_leg_deg'] = round(float(free_deg.mean()), 1) if free_deg.size else 0.0

        if m['landing_tilt_deg'] > c['WEAK_LANDING_TILT_DEG']:
            diag.add('landing_tilt')
        if m['landing_knee_deg'] > c['WEAK_LANDING_KNEE_DEG']:
            diag.add('stiff_knee')
        if m['exit_hold_s'] < c['WEAK_EXIT_HOLD_S']:
            diag.add('short_exit')
        if m['free_leg_deg'] < 20:
            diag.add('free_leg')

        landing_codes = {'fall', 'hand_touch', 'hands_down', 'two_foot', 'step_out', 'wrong_foot'}
        has_landing_error = any(e.code in landing_codes for e in res.errors)
        if not has_landing_error and res.executed_jump and \
                diag & {'landing_tilt', 'stiff_knee', 'short_exit'}:
            res.errors.append(DetectedError('weak_landing', float(t[land]) - 0.05,
                                            float(t[min(end, land + f.frames(0.6))]), confidence=0.6))

        # Сильные стороны и усложнения
        air = slice(a, land)
        if f.wrists_above_head[air].mean() > 0.5:
            res.strengths.append(Note('arms_over_head_air'))
        if f.wrists_above_head[exit_slice].mean() > 0.5:
            res.strengths.append(Note('arms_over_head_exit'))
        if m['exit_hold_s'] >= 2 * c['PERFECT_MIN_EXIT_HOLD_S'] and m['free_leg_deg'] >= 30:
            res.strengths.append(Note('long_exit', {'seconds': m['exit_hold_s']}))

        res.perfect = (
            not res.errors
            and res.executed_jump == res.target_jump
            and res.rotation_confidence >= c['MIN_ROTATION_CONFIDENCE']
            and m['landing_foot'] == ctx.expected_landing_foot
            and m['landing_tilt_deg'] <= c['PERFECT_MAX_TILT_DEG']
            and m['landing_knee_deg'] <= c['WEAK_LANDING_KNEE_DEG']
            and m['exit_hold_s'] >= c['PERFECT_MIN_EXIT_HOLD_S']
            and m['free_leg_deg'] >= 20
        )
        if not res.errors and not res.perfect:
            res.warnings.append(Note('perfect_unconfirmed'))
