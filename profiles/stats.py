"""Персональная статистика — только из реальных данных (видео пользователя и их отчёты).

Попытка прыжка = видео владельца с отчётом, в котором есть прыжок (вердикт не «нет прыжка»
и не «не удалось оценить»). Нет данных — пустые списки и None, никаких «примерных» чисел.
Тексты здесь не собираются: только коды и числа (подписи — в шаблонах и presenters).
"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime

from django.conf import settings
from django.utils import timezone

from analyzer.attempts import jump_code
from analyzer.models import JumpReport, Video
from analyzer.services.assessment.observations import SUCCESS_VERDICTS

NOT_A_JUMP = ('no_jump', 'unknown')


@dataclass
class AttemptRow:
    video_id: int
    title: str
    when: datetime
    day: date
    code: str
    verdict: str
    total: float
    base_value: float
    clean: bool
    perfect: bool
    air_time: float | None
    error_codes: list[str] = field(default_factory=list)


def attempts_for(user, videos=None) -> list[AttemptRow]:
    """Попытки пользователя по времени загрузки (старые сначала)."""
    min_conf = settings.ANALYZER.get('MIN_ERROR_CONFIDENCE', 0.6)
    qs = Video.objects.filter(owner=user) if videos is None else videos
    reports = (JumpReport.objects.filter(video__in=qs).exclude(verdict__in=NOT_A_JUMP)
               .select_related('video').prefetch_related('errors').order_by('video__created_at'))
    rows = []
    for r in reports:
        v = r.video
        code = jump_code(v, r)
        if not code:
            continue
        air = (r.metrics or {}).get('air_time_s')
        rows.append(AttemptRow(
            video_id=v.pk, title=v.title, when=v.created_at, day=timezone.localdate(v.created_at),
            code=code, verdict=r.verdict, total=float(r.total), base_value=float(r.base_value_declared),
            clean=r.verdict in SUCCESS_VERDICTS, perfect=r.verdict == 'perfect',
            air_time=float(air) if isinstance(air, (int, float)) else None,
            error_codes=[e.code for e in r.errors.all() if e.confidence >= min_conf]))
    return rows


def summary(user, rows: list[AttemptRow] | None = None) -> dict:
    rows = attempts_for(user) if rows is None else rows
    videos = Video.objects.filter(owner=user)
    clean = sum(r.clean for r in rows)
    return {
        'videos': videos.count(),
        'analyzed': JumpReport.objects.filter(video__owner=user).count(),
        'jumps': len(rows),
        'clean': clean,
        'clean_rate': round(100 * clean / len(rows)) if rows else None,
        'sessions': len({r.day for r in rows}),
        'best': max(rows, key=lambda r: r.total) if rows else None,
        'last_day': rows[-1].day if rows else None,
        'processing': videos.filter(status__in=[s for s in Video.IN_PROGRESS]).count(),
    }


def by_jump(rows: list[AttemptRow]) -> list[dict]:
    """Статистика по каждому прыжку (коду): попытки, чистые, средний и лучший балл, полёт."""
    groups: dict[str, list[AttemptRow]] = defaultdict(list)
    for r in rows:
        groups[r.code].append(r)
    out = []
    for code, items in groups.items():
        airs = [r.air_time for r in items if r.air_time is not None]
        clean = sum(r.clean for r in items)
        out.append({
            'code': code, 'attempts': len(items), 'clean': clean,
            'clean_rate': round(100 * clean / len(items)),
            'avg': round(sum(r.total for r in items) / len(items), 2),
            'best': round(max(r.total for r in items), 2),
            'last': items[-1].day,
            'avg_air': round(sum(airs) / len(airs), 2) if airs else None,
            # тренд: средний балл последних 3 против первых 3 (только если попыток ≥ 6)
            'trend': (round(sum(r.total for r in items[-3:]) / 3 - sum(r.total for r in items[:3]) / 3, 2)
                      if len(items) >= 6 else None),
        })
    out.sort(key=lambda x: (-x['attempts'], x['code']))
    return out


def sessions(rows: list[AttemptRow]) -> list[dict]:
    """История тренировок: дни загрузки видео (новые сверху)."""
    days: dict[date, list[AttemptRow]] = defaultdict(list)
    for r in rows:
        days[r.day].append(r)
    out = []
    for day, items in sorted(days.items(), reverse=True):
        out.append({'day': day, 'attempts': items, 'count': len(items),
                    'clean': sum(r.clean for r in items),
                    'best': max(items, key=lambda r: r.total),
                    'codes': sorted({r.code for r in items})})
    return out


def recurring_errors(rows: list[AttemptRow], min_attempts: int = 2) -> list[dict]:
    """Ошибки, которые встречались хотя бы в `min_attempts` попытках (по числу попыток)."""
    counter: Counter[str] = Counter()
    codes_by_error: dict[str, set] = defaultdict(set)
    last_seen: dict[str, date] = {}
    for r in rows:
        for code in set(r.error_codes):
            counter[code] += 1
            codes_by_error[code].add(r.code)
            last_seen[code] = r.day
    return [{'code': code, 'count': n, 'share': round(100 * n / len(rows)),
             'jumps': sorted(codes_by_error[code]), 'last': last_seen[code]}
            for code, n in counter.most_common() if n >= min_attempts]


def dynamics(rows: list[AttemptRow], code: str | None) -> list[AttemptRow]:
    return [r for r in rows if r.code == code] if code else []


def achievements(rows: list[AttemptRow]) -> list[dict]:
    """Личные достижения по реальным попыткам: код, параметры и дата, когда получено."""
    out: list[dict] = []

    def add(key, row, **params):
        out.append({'key': key, 'day': row.day, 'video_id': row.video_id, 'params': params})

    if not rows:
        return out
    add('first_analysis', rows[0])
    first_clean = next((r for r in rows if r.clean), None)
    if first_clean:
        add('first_clean', first_clean, code=first_clean.code)
    first_perfect = next((r for r in rows if r.perfect), None)
    if first_perfect:
        add('first_perfect', first_perfect, code=first_perfect.code)
    for revs, key in (('2', 'first_double'), ('3', 'first_triple'), ('4', 'first_quad')):
        row = next((r for r in rows if r.clean and r.code.startswith(revs)), None)
        if row:
            add(key, row, code=row.code)
    axel = next((r for r in rows if r.clean and r.code.endswith('A')), None)
    if axel:
        add('first_axel', axel, code=axel.code)
    streak, best_streak_row = 0, None
    for r in rows:
        streak = streak + 1 if r.clean else 0
        if streak == 3 and best_streak_row is None:
            best_streak_row = r
    if best_streak_row:
        add('clean_streak', best_streak_row, n=3)
    for n in (10, 50, 100):
        if len(rows) >= n:
            add('jumps_count', rows[n - 1], n=n)
    out.sort(key=lambda a: a['day'], reverse=True)
    return out


def personal_bests(rows: list[AttemptRow]) -> dict[str, AttemptRow]:
    best: dict[str, AttemptRow] = {}
    for r in rows:
        if r.code not in best or r.total > best[r.code].total:
            best[r.code] = r
    return best


def goal_progress(goal, rows: list[AttemptRow]) -> dict:
    """Прогресс цели по реальным попыткам после её создания (для целей с прыжком)."""
    if not goal.jump:
        return {'measurable': False}
    since = [r for r in rows if r.code == goal.jump and r.when >= goal.created_at]
    clean = sum(r.clean for r in since)
    target = goal.target_clean
    return {
        'measurable': True, 'attempts': len(since), 'clean': clean, 'target': target,
        'percent': min(100, round(100 * clean / target)) if target else None,
        'reached': bool(target and clean >= target),
        'overdue': bool(goal.deadline and goal.status == 'active' and goal.deadline < timezone.localdate()),
    }
