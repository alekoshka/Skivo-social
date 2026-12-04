"""Данные профиля для ИИ-помощника — только то, что пользователь разрешил в настройках.

- Разделы: спортивный профиль, статистика и результаты анализа, цели, комментарии тренера
  (Profile.ai_use_*). Ничего не разрешено → контекста нет.
- Никогда не отправляются: имя и фамилия, email, дата рождения, страна и город, рост и вес,
  аватар, видео и кадры. Несовершеннолетнему без согласия родителя контекст не собирается.
- У каждого раздела указан источник: что ввёл сам пользователь, что посчитал автоматический
  анализ (может ошибаться), что написал тренер (мнение). Пробелы в данных перечислены явно,
  чтобы модель не додумывала.
"""
from __future__ import annotations

import json

from analyzer.models import CoachNote

from . import stats, texts
from .models import CoachLink, Profile, TrainingGoal

MAX_ATTEMPTS = 15
MAX_NOTES = 10


def allowed(profile: Profile) -> bool:
    return not profile.restricted and any(
        (profile.ai_use_profile, profile.ai_use_stats, profile.ai_use_goals, profile.ai_use_coach_notes))


def build(user) -> str | None:
    profile, _ = Profile.objects.get_or_create(user=user)
    if not allowed(profile):
        return None
    data: dict = {'role': profile.role, 'shared_sections': [], 'not_shared': [], 'data_gaps': []}

    def section(flag, name):
        (data['shared_sections'] if flag else data['not_shared']).append(name)
        return flag

    if section(profile.ai_use_profile, 'sport_profile'):
        data['sport_profile'] = {
            'source': 'entered by the user',
            'discipline': profile.get_discipline_display() if profile.discipline else None,
            'rank': profile.get_rank_display() if profile.rank else None,
            'experience_years': profile.experience_years,
            'rotation_direction': profile.rotation_direction or None,
            'learning_jumps': profile.learning_jumps or [],
        }

    rows = stats.attempts_for(user) if (profile.ai_use_stats or profile.ai_use_goals) else []
    if section(profile.ai_use_stats, 'statistics'):
        if not rows:
            data['data_gaps'].append('no analysed jumps yet')
        summ = stats.summary(user, rows)
        data['statistics'] = {
            'source': "site's automatic video analysis; it can be wrong",
            'analysed_jumps': summ['jumps'], 'clean_jumps': summ['clean'],
            'clean_rate_percent': summ['clean_rate'], 'training_days': summ['sessions'],
            'by_jump': [{'jump': j['code'], 'attempts': j['attempts'], 'clean': j['clean'],
                         'avg_score': j['avg'], 'best_score': j['best'], 'avg_air_time_s': j['avg_air']}
                        for j in stats.by_jump(rows)],
            'recurring_errors': [{'error': texts.error_title(e['code']), 'attempts': e['count'],
                                  'jumps': e['jumps']} for e in stats.recurring_errors(rows)],
            'latest_attempts': [{'date': r.day.isoformat(), 'jump': r.code, 'verdict': r.verdict,
                                 'score': r.total, 'errors': [texts.error_title(c) for c in r.error_codes]}
                                for r in rows[-MAX_ATTEMPTS:]],
        }

    if section(profile.ai_use_goals, 'goals'):
        goals = TrainingGoal.objects.filter(user=user).exclude(status=TrainingGoal.Status.ARCHIVED)
        if not goals:
            data['data_gaps'].append('no training goals set')
        data['goals'] = {
            'source': 'entered by the user; progress counted from analysed attempts',
            'items': [{'goal': g.title, 'jump': g.jump or None, 'status': g.status,
                       'deadline': g.deadline.isoformat() if g.deadline else None,
                       'progress': stats.goal_progress(g, rows)} for g in goals],
        }

    if section(profile.ai_use_coach_notes, 'coach_comments'):
        coaches = CoachLink.objects.filter(athlete=user, status=CoachLink.Status.ACCEPTED) \
            .values_list('coach_id', flat=True)
        notes = (CoachNote.objects.filter(video__owner=user, author_id__in=list(coaches))
                 .select_related('video').order_by('-created_at')[:MAX_NOTES])
        if not notes:
            data['data_gaps'].append('no coach comments')
        data['coach_comments'] = {
            'source': "coach's opinion, not a measurement",
            'items': [{'date': n.created_at.date().isoformat(), 'video': n.video.title,
                       'main_tip': n.is_recommendation, 'text': n.text[:500]} for n in notes],
        }
    return json.dumps(data, ensure_ascii=False, default=str)
