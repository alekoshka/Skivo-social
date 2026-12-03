"""Страницы профиля. Все изменения — POST с CSRF; права проверяются здесь, на сервере."""
from __future__ import annotations

import json

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model, logout
from django.contrib.auth.decorators import login_required
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme, urlencode
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from analyzer.models import CoachNote, Video
from analyzer.permissions import visible_videos
from analyzer.services.assessment.knowledge import ERRORS

from . import charts, notify, social, stats, texts, tiles
from .forms import (AboutForm, AccountBasicsForm, AvatarForm, CoachRequestForm, DeleteAccountForm,
                    GoalForm, GuardianConsentForm, NotificationsForm, OnboardingAboutForm,
                    OptionalAvatarForm, PreferencesForm, PrivacyForm, RoleForm, SharingForm,
                    SportForm, username_problem)
from .models import CoachLink, Follow, Notification, Profile, TrainingGoal, conf

User = get_user_model()
get_profile = notify.get_profile


def _safe_next(request, fallback: str) -> str:
    nxt = request.POST.get('next') or request.GET.get('next') or ''
    if nxt and url_has_allowed_host_and_scheme(nxt, {request.get_host()}, request.is_secure()):
        return nxt
    return fallback


# ====================================================================== данные для страниц
def stats_context(user, jump: str | None = None) -> dict:
    """Статистика пользователя для шаблона (своя страница и страница для тренера)."""
    rows = stats.attempts_for(user)
    per_jump = stats.by_jump(rows)
    for j in per_jump:
        j['label'] = texts.jump_label(j['code'])
    codes = [j['code'] for j in per_jump]
    chosen = jump if jump in codes else (codes[0] if codes else None)
    dyn = stats.dynamics(rows, chosen)
    line = charts.line_chart([
        {'value': r.total, 'label': r.day.strftime('%d.%m'),
         'tip': f'{r.code} · {r.total:.2f} · {r.day:%d.%m.%Y}',
         'href': reverse('analyzer:detail', args=[r.video_id]), 'clean': r.clean}
        for r in dyn])
    recurring = stats.recurring_errors(rows)
    for e in recurring:
        e['title'] = texts.error_title(e['code'])
    bars = charts.bar_chart([{'label': e['title'], 'value': e['count'],
                              'tip': f"{e['title']}: {e['count']}"} for e in recurring[:6]])
    sessions = stats.sessions(rows)
    return {
        'summary': stats.summary(user, rows), 'per_jump': per_jump, 'jump_codes': codes,
        'chosen_jump': chosen, 'chosen_label': texts.jump_label(chosen) if chosen else '',
        'dynamics': dyn, 'line': line, 'recurring': recurring, 'bars': bars,
        'sessions': sessions[:30], 'sessions_total': len(sessions),
        'achievements': [texts.achievement(a) for a in stats.achievements(rows)],
        'rows': rows,
        # справочник ошибок — внизу вкладки «Статистика» (раньше отдельный пункт меню)
        'error_reference': ERRORS.items(),
    }


def goals_context(user, rows) -> list[dict]:
    return [{'goal': g, 'progress': stats.goal_progress(g, rows),
             'jump_label': texts.jump_label(g.jump) if g.jump else ''}
            for g in TrainingGoal.objects.filter(user=user)]


# ====================================================================== свой профиль
PROFILE_TABS = ('videos', 'overview', 'jumps', 'history', 'goals')
STATS_TABS = ('overview', 'jumps', 'history')


def _tab(request) -> str:
    tab = request.GET.get('tab', 'videos')
    return tab if tab in PROFILE_TABS else 'videos'


@login_required
def home(request):
    profile = get_profile(request.user)
    tab = _tab(request)
    ctx = stats_context(request.user, request.GET.get('jump'))
    pending = CoachLink.objects.filter(
        Q(athlete=request.user) | Q(coach=request.user), status=CoachLink.Status.PENDING
    ).exclude(initiated_by=request.user).count()
    videos = Video.objects.filter(owner=request.user).select_related('report')
    ctx.update({
        'profile': profile, 'owner': request.user, 'tab': tab, 'own': True,
        'goals': goals_context(request.user, ctx['rows']),
        'goal_form': GoalForm(prefix='goal'),
        'pending_requests': pending,
        'coaches': CoachLink.objects.filter(athlete=request.user, status=CoachLink.Status.ACCEPTED)
                                    .select_related('coach__profile'),
        'athletes_count': CoachLink.objects.filter(coach=request.user,
                                                   status=CoachLink.Status.ACCEPTED).count(),
        'learning': [(c, texts.jump_label(c)) for c in profile.learning_jumps],
        'tiles': tiles.video_tiles(videos[:60]) if tab == 'videos' else [],
        'videos_count': videos.count(),
        'follow_counts': social.counts(request.user),
        'arsenal': tiles.arsenal(ctx['per_jump'], profile.learning_jumps),
        'show_stats': True, 'show_goals': True,
    })
    return render(request, 'profiles/home.html', ctx)


# ====================================================================== чужой профиль
def _link_between(viewer, owner):
    if not viewer.is_authenticated:
        return None
    return CoachLink.objects.filter(coach=viewer, athlete=owner, status=CoachLink.Status.ACCEPTED).first()


@login_required
def view_profile(request, username):
    owner = get_object_or_404(User, username=username, is_active=True)
    if owner == request.user:
        return redirect('profiles:home')
    profile = get_profile(owner)
    link = _link_between(request.user, owner)
    if not social.can_view_profile(request.user, owner):
        raise Http404   # не раскрываем, что такой профиль есть
    me = get_profile(request.user)
    show_stats = bool(link and link.share_stats)
    show_goals = bool(link and link.share_goals)
    tab = _tab(request)
    if (tab in STATS_TABS and not show_stats) or (tab == 'goals' and not show_goals):
        tab = 'videos'
    ctx = {'profile': profile, 'owner': owner, 'link': link, 'own': False, 'tab': tab,
           'show_stats': show_stats, 'show_goals': show_goals,
           'learning': [(c, texts.jump_label(c)) for c in profile.learning_jumps]}
    if show_stats:
        ctx.update(stats_context(owner, request.GET.get('jump')))
    if show_goals:
        rows = ctx.get('rows') or stats.attempts_for(owner)
        ctx['goals'] = goals_context(owner, rows)
    videos = visible_videos(request.user, Video.objects.filter(owner=owner))
    videos = videos.select_related('report')
    ctx['videos_count'] = videos.count()
    ctx['tiles'] = tiles.video_tiles(videos[:60])
    # арсенал — часть спортивного профиля: виден, если он открыт этому зрителю
    if not link or link.share_profile:
        per_jump = ctx.get('per_jump')
        if per_jump is None and not link:
            per_jump = []      # публичная карточка: без статистики — только «учу»
        ctx['arsenal'] = tiles.arsenal(per_jump or [], profile.learning_jumps)
    # кнопка связи тренер ↔ спортсмен
    open_link = CoachLink.objects.filter(
        Q(athlete=owner, coach=request.user) | Q(athlete=request.user, coach=owner),
        status__in=CoachLink.ACTIVE).first()
    can_request = (open_link is None and me.role != profile.role
                   and {me.role, profile.role} == {Profile.Role.ATHLETE, Profile.Role.COACH})
    ctx.update({'open_link': open_link, 'can_request': can_request, 'me': me,
                'follow_counts': social.counts(owner),
                'is_following': social.is_following(request.user, owner),
                'follows_me': social.is_following(owner, request.user),
                'can_follow': social.can_follow(request.user, owner),
                'can_message': social.can_message(request.user, owner),
                'athletes_count': CoachLink.objects.filter(coach=owner, status=CoachLink.Status.ACCEPTED).count()
                if profile.is_coach else None})
    return render(request, 'profiles/view.html', ctx)


# ====================================================================== знакомство
# Как в макете: «Кто вы» → «Ваш профиль»; несовершеннолетнему без согласия — ещё шаг родителей.
STEPS = ['role', 'profile', 'guardian']


def _steps_for(profile) -> list[str]:
    return [s for s in STEPS if s != 'guardian' or (profile.is_minor and not profile.has_guardian_consent)]


def _geo_country_name(request) -> str:
    """Название страны по IP (локальная база DB-IP, без внешних сервисов) на языке страницы."""
    from analyzer import geo
    reader = geo._get_reader()
    ip = geo.client_ip(request)
    if reader is None or not ip:
        return ''
    try:
        import ipaddress
        if not ipaddress.ip_address(ip).is_global:
            return ''
        names = ((reader.get(ip) or {}).get('country') or {}).get('names') or {}
    except Exception:
        return ''
    lang = (request.LANGUAGE_CODE or 'en').split('-')[0]
    return names.get({'zh': 'zh-CN'}.get(lang, lang)) or names.get('en', '')


@login_required
def onboarding(request, step=None):
    profile = get_profile(request.user)
    steps = _steps_for(profile)
    if step is None:
        if profile.onboarding == Profile.Onboarding.DONE and not request.GET.get('next'):
            return redirect('profiles:home')        # ссылка из письма после пройденной анкеты
        step = steps[0]
    if step not in steps:
        return redirect('profiles:onboarding_step', step=steps[0])
    idx = steps.index(step)
    nxt = _safe_next(request, reverse('profiles:home'))

    def go_next():
        # шаги пересчитываются: после даты рождения может понадобиться согласие родителя
        profile.refresh_from_db()
        later = [s for s in _steps_for(profile) if STEPS.index(s) > STEPS.index(step)]
        if later:
            url = reverse('profiles:onboarding_step', kwargs={'step': later[0]})
            return redirect(f'{url}?{urlencode({"next": nxt})}')
        profile.onboarding = Profile.Onboarding.DONE
        profile.save(update_fields=['onboarding'])
        messages.success(request, _('Your profile is ready. You can change everything in Settings.'))
        return redirect(nxt)

    geo_country = ''
    about_initial = {}
    if step == 'profile' and not profile.country:
        geo_country = _geo_country_name(request)
        if geo_country:
            about_initial['country'] = geo_country
    forms_by_step = {
        'role': lambda data, files: [RoleForm(data, instance=profile, prefix='r')],
        'profile': lambda data, files: [AccountBasicsForm(data, instance=request.user, prefix='u'),
                                        OnboardingAboutForm(data, instance=profile, prefix='a',
                                                            initial=about_initial),
                                        OptionalAvatarForm(data, files, prefix='av')],
        'guardian': lambda data, files: [GuardianConsentForm(data, instance=profile, prefix='g')],
    }
    if request.method == 'POST':
        action = request.POST.get('action', 'save')
        if action == 'later':
            profile.onboarding = Profile.Onboarding.DISMISSED
            profile.save(update_fields=['onboarding'])
            messages.info(request, _('You can finish your profile any time from the profile page.'))
            return redirect(nxt)
        if action == 'skip' and step != 'guardian':
            return go_next()
        forms = forms_by_step[step](request.POST, request.FILES)
        if all(f.is_valid() for f in forms):
            with transaction.atomic():
                for f in forms:
                    if isinstance(f, OptionalAvatarForm):
                        _save_avatar(profile, f.cleaned_data.get('avatar'))
                    else:
                        f.save()
            return go_next()
    else:
        forms = forms_by_step[step](None, None)
    return render(request, 'profiles/onboarding.html', {
        'profile': profile, 'step': step, 'steps': steps, 'index': idx + 1, 'total': len(steps),
        'forms': forms, 'next': nxt, 'geo_country': geo_country,
        'prev_step': steps[idx - 1] if idx > 0 else None,
        'roles': [(Profile.Role.ATHLETE, _('Athlete'), _('Jump analysis and progress')),
                  (Profile.Role.COACH, _('Coach'), _('Your students’ videos and notes'))],
    })


def _save_avatar(profile, processed):
    """Сохранить уже проверенное и пересжатое фото (avatars.process_avatar), старое — удалить."""
    if not processed:
        return
    old = profile.avatar.name if profile.avatar else ''
    profile.avatar.save('avatar.webp', processed, save=True)
    if old:
        profile.avatar.storage.delete(old)


@login_required
def check_email(request):
    """«Проверьте почту» после регистрации. Подтверждение необязательно — можно продолжить сразу."""
    from allauth.account.models import EmailAddress
    user = request.user
    address = EmailAddress.objects.filter(user=user, email__iexact=user.email).first() if user.email else None
    nxt = _safe_next(request, reverse('profiles:onboarding'))
    if request.method == 'POST' and request.POST.get('action') == 'resend':
        sent = False
        if address and not address.verified:
            try:
                from allauth.account.internal.flows.email_verification import send_verification_email_to_address
                sent = send_verification_email_to_address(request, address)
            except Exception:       # pragma: no cover — сбой почты не должен ронять страницу
                sent = False
        if sent:
            messages.success(request, _('We sent the link again.'))
        else:
            messages.error(request, _('Could not send the email right now. Try again in a few minutes.'))
        return redirect(f"{reverse('profiles:check_email')}?{urlencode({'next': nxt})}")
    return render(request, 'profiles/check_email.html', {
        'profile': get_profile(user), 'email': user.email, 'verified': bool(address and address.verified),
        'webmail': _webmail_url(user.email), 'next': nxt,
        'continue_url': f"{reverse('profiles:onboarding')}?{urlencode({'next': nxt})}"
        if not nxt.startswith(reverse('profiles:onboarding')) else nxt,
    })


WEBMAIL = {
    'gmail.com': 'https://mail.google.com/', 'googlemail.com': 'https://mail.google.com/',
    'yandex.ru': 'https://mail.yandex.ru/', 'yandex.kz': 'https://mail.yandex.kz/', 'ya.ru': 'https://mail.yandex.ru/',
    'mail.ru': 'https://e.mail.ru/', 'bk.ru': 'https://e.mail.ru/', 'inbox.ru': 'https://e.mail.ru/', 'list.ru': 'https://e.mail.ru/',
    'outlook.com': 'https://outlook.live.com/mail/', 'hotmail.com': 'https://outlook.live.com/mail/',
    'live.com': 'https://outlook.live.com/mail/', 'icloud.com': 'https://www.icloud.com/mail/',
    'yahoo.com': 'https://mail.yahoo.com/', 'gmx.de': 'https://www.gmx.net/', 'web.de': 'https://web.de/',
    'naver.com': 'https://mail.naver.com/', 'qq.com': 'https://mail.qq.com/',
}


def _webmail_url(email: str) -> str:
    return WEBMAIL.get((email or '').rsplit('@', 1)[-1].lower(), '')


@login_required
def username_check(request):
    """Проверка «имя свободно» для поля имени пользователя (JSON, только чтение)."""
    from django.http import JsonResponse
    problem = username_problem(request.GET.get('u', ''), request.user)
    return JsonResponse({'ok': problem is None, 'message': problem or _('Username is available')})


# ====================================================================== редактирование профиля
@login_required
def edit_profile(request):
    profile = get_profile(request.user)
    data = request.POST if request.method == 'POST' else None
    files = request.FILES if request.method == 'POST' else None
    basics = AccountBasicsForm(data, instance=request.user, prefix='u')
    role = RoleForm(data, instance=profile, prefix='r')
    about = AboutForm(data, instance=profile, prefix='a')
    sport = SportForm(data, instance=profile, prefix='s', initial={'learning_jumps': profile.learning_jumps})
    avatar = OptionalAvatarForm(data, files, prefix='av')
    forms = [basics, role, about, sport, avatar]
    if request.method == 'POST':
        if all(f.is_valid() for f in forms):
            with transaction.atomic():
                for f in (basics, role, about, sport):
                    f.save()
                _save_avatar(profile, avatar.cleaned_data.get('avatar'))
            if profile.is_minor:
                _enforce_minor_privacy(profile)
            messages.success(request, _('Saved.'))
            return redirect('profiles:home')
        messages.error(request, _('Please correct the errors below.'))
    return render(request, 'profiles/edit.html', {
        'profile': profile, 'basics': basics, 'role_form': role, 'about': about, 'sport': sport,
        'avatar_form': avatar,
        'roles': [(Profile.Role.ATHLETE, _('Athlete')), (Profile.Role.COACH, _('Coach'))],
    })


# ====================================================================== настройки
SETTINGS_TABS = ('preferences', 'notifications', 'privacy', 'account')


def _wants_json(request) -> bool:
    return request.headers.get('X-Requested-With') == 'fetch'


@login_required
def settings_view(request):
    from django.http import JsonResponse
    profile = get_profile(request.user)
    tab = request.POST.get('tab') or request.GET.get('tab') or ''
    if tab == 'profile':
        return redirect('profiles:edit')        # имя, роль, «о себе», спорт — на странице редактирования
    data = request.POST if request.method == 'POST' else None
    forms = {
        'preferences': [PreferencesForm(data, instance=profile, prefix='pref')],
        'notifications': [NotificationsForm(data, instance=profile, prefix='n')],
        'privacy': [PrivacyForm(data, instance=profile, prefix='p')],
        'account': [],
    }
    if request.method == 'POST':
        current = forms.get(tab) or []
        old_language = profile.language      # до is_valid(): ModelForm меняет instance при проверке
        if current and all(f.is_valid() for f in current):
            with transaction.atomic():
                for f in current:
                    f.save()
            if profile.is_minor:
                _enforce_minor_privacy(profile)
            if _wants_json(request):
                response = JsonResponse({'ok': True, 'message': _('Saved.'),
                                         'reload': tab == 'preferences' and profile.language != old_language})
            else:
                messages.success(request, _('Saved.'))
                response = redirect(f"{reverse('profiles:settings')}#{tab}")
            if tab == 'preferences':
                _apply_language_cookie(response, profile)
            return response
        if _wants_json(request):
            errors = [str(e) for f in current for errs in f.errors.values() for e in errs]
            return JsonResponse({'ok': False, 'message': errors[0] if errors else _('Please correct the errors below.')},
                                status=400)
        if current:
            messages.error(request, _('Please correct the errors below.'))
        # невалидные формы показываем только в своём разделе, остальные — без данных
        for name in SETTINGS_TABS:
            if name != tab:
                forms[name] = _unbound(forms[name], profile, request.user)
    return render(request, 'profiles/settings.html', {
        'profile': profile, 'tab': tab, 'forms': forms,
        'has_password': request.user.has_usable_password(),
        'google_linked': request.user.socialaccount_set.exists()
        if hasattr(request.user, 'socialaccount_set') else False,
    })


def _unbound(forms, profile, user):
    out = []
    for f in forms:
        kwargs = {'instance': f.instance, 'prefix': f.prefix}
        if isinstance(f, SportForm):
            kwargs['initial'] = {'learning_jumps': profile.learning_jumps}
        out.append(type(f)(None, **kwargs))
    return out


def _enforce_minor_privacy(profile):
    """Несовершеннолетний: профиль и все его видео — только приватные."""
    changed = []
    for name in ('profile_visibility', 'default_video_visibility'):
        if getattr(profile, name) != Profile.Visibility.PRIVATE:
            setattr(profile, name, Profile.Visibility.PRIVATE)
            changed.append(name)
    if changed:
        profile.save(update_fields=changed)
    Video.objects.filter(owner=profile.user).update(visibility=Video.Visibility.PRIVATE)


def _apply_language_cookie(response, profile):
    if profile.language:
        response.set_cookie(settings.LANGUAGE_COOKIE_NAME, profile.language,
                            max_age=365 * 24 * 3600, samesite='Lax')
    else:
        response.delete_cookie(settings.LANGUAGE_COOKIE_NAME)


@login_required
@require_POST
def avatar_upload(request):
    profile = get_profile(request.user)
    form = AvatarForm(request.POST, request.FILES)
    if form.is_valid():
        old = profile.avatar.name if profile.avatar else ''
        profile.avatar.save('avatar.webp', form.cleaned_data['avatar'], save=True)
        if old:
            profile.avatar.storage.delete(old)
        messages.success(request, _('Avatar updated.'))
    else:
        for err in form.errors.get('avatar', []):
            messages.error(request, err)
    return redirect(_safe_next(request, reverse('profiles:edit')))


@login_required
@require_POST
def avatar_remove(request):
    profile = get_profile(request.user)
    if profile.avatar:
        profile.avatar.delete(save=True)
        messages.success(request, _('Avatar removed.'))
    return redirect(_safe_next(request, reverse('profiles:edit')))


@login_required
def guardian(request):
    """Согласие родителя / законного представителя для несовершеннолетнего."""
    profile = get_profile(request.user)
    if not profile.is_minor:
        return redirect('profiles:settings')
    form = GuardianConsentForm(request.POST or None, instance=profile)
    if request.method == 'POST':
        if request.POST.get('action') == 'revoke':
            _revoke_consent(profile)
            messages.success(request, _('Consent withdrawn. Coach links and AI access are switched off.'))
            return redirect(f"{reverse('profiles:settings')}#privacy")
        if form.is_valid():
            form.save()
            messages.success(request, _('Thank you. Guardian consent is recorded.'))
            return redirect(f"{reverse('profiles:settings')}#privacy")
    return render(request, 'profiles/guardian.html', {'profile': profile, 'form': form})


def _revoke_consent(profile):
    profile.guardian_consent_at = None
    profile.ai_use_profile = profile.ai_use_stats = profile.ai_use_goals = profile.ai_use_coach_notes = False
    profile.save()
    for link in CoachLink.objects.filter(athlete=profile.user, status__in=CoachLink.ACTIVE):
        link.close(CoachLink.Status.ENDED)


# ====================================================================== тренеры
@login_required
def coaching(request):
    me = request.user
    profile = get_profile(me)
    links = CoachLink.objects.filter(Q(athlete=me) | Q(coach=me)).select_related(
        'athlete__profile', 'coach__profile', 'initiated_by')
    incoming = [l for l in links if l.is_pending and l.initiated_by_id != me.pk]
    outgoing = [l for l in links if l.is_pending and l.initiated_by_id == me.pk]
    active = [l for l in links if l.is_active]
    past = [l for l in links if not l.is_pending and not l.is_active][:20]
    return render(request, 'profiles/coaching.html', {
        'profile': profile, 'incoming': incoming, 'outgoing': outgoing, 'active': active,
        'past': past, 'request_form': CoachRequestForm(),
        'sharing_forms': {l.pk: SharingForm(instance=l, prefix=f'l{l.pk}')
                          for l in active + incoming + outgoing if l.athlete_id == me.pk},
    })


@login_required
@require_POST
def coach_request(request):
    me = request.user
    profile = get_profile(me)
    form = CoachRequestForm(request.POST)
    back = redirect('profiles:coaching')
    if not form.is_valid():
        messages.error(request, _('Enter a username.'))
        return back
    target = User.objects.filter(username__iexact=form.cleaned_data['username'].strip(),
                                 is_active=True).first()
    want_role = Profile.Role.ATHLETE if profile.is_coach else Profile.Role.COACH
    if target is None or target == me or get_profile(target).role != want_role:
        messages.error(request, _('No coach with this username.') if want_role == Profile.Role.COACH
                       else _('No athlete with this username.'))
        return back
    athlete, coach = (target, me) if profile.is_coach else (me, target)
    if get_profile(athlete).restricted and athlete == me:
        messages.error(request, _('A parent or guardian must give consent before you can link a coach.'))
        return redirect('profiles:guardian')
    if CoachLink.objects.filter(initiated_by=me, status=CoachLink.Status.PENDING).count() \
            >= conf()['MAX_PENDING_REQUESTS']:
        messages.error(request, _('Too many requests are waiting for an answer. Cancel some first.'))
        return back
    try:
        with transaction.atomic():
            link = CoachLink.objects.create(athlete=athlete, coach=coach, initiated_by=me,
                                            message=form.cleaned_data['message'])
    except IntegrityError:
        messages.error(request, _('You already have a request or a link with this user.'))
        return back
    notify.send(target, Notification.Kind.COACH_REQUEST, {'name': get_profile(me).display_name},
                reverse('profiles:coaching'))
    messages.success(request, _('Request sent to %(name)s.') % {'name': get_profile(target).display_name})
    return redirect(f"{reverse('profiles:coaching')}#link-{link.pk}")


def _my_link(request, pk):
    link = get_object_or_404(CoachLink, pk=pk)
    if request.user.pk not in (link.athlete_id, link.coach_id):
        raise Http404
    return link


@login_required
@require_POST
def coach_respond(request, pk, action):
    link = _my_link(request, pk)
    me = request.user
    other = link.other(me)
    name = {'name': get_profile(me).display_name}
    if action in ('accept', 'decline'):
        if not link.is_pending or link.initiated_by_id == me.pk:
            raise Http404
        if action == 'accept':
            if get_profile(link.athlete).restricted:
                if me == link.athlete:
                    messages.error(request, _('A parent or guardian must give consent before you can link a coach.'))
                    return redirect('profiles:guardian')
                messages.error(request, _('This athlete cannot accept coach links yet.'))
                return redirect('profiles:coaching')
            if me == link.athlete:
                sharing = SharingForm(request.POST, instance=link, prefix=f'l{link.pk}')
                if sharing.is_valid():
                    sharing.save()
            link.close(CoachLink.Status.ACCEPTED)
            notify.send(other, Notification.Kind.COACH_ACCEPTED, name, reverse('profiles:coaching'))
            messages.success(request, _('Link is active.'))
        else:
            link.close(CoachLink.Status.DECLINED)
            notify.send(other, Notification.Kind.COACH_DECLINED, name, reverse('profiles:coaching'))
            messages.success(request, _('Request declined.'))
    elif action == 'cancel':
        if not link.is_pending or link.initiated_by_id != me.pk:
            raise Http404
        link.close(CoachLink.Status.CANCELLED)
        messages.success(request, _('Request cancelled.'))
    elif action == 'end':
        if not link.is_active:
            raise Http404
        link.close(CoachLink.Status.ENDED)
        notify.send(other, Notification.Kind.COACH_ENDED, name, reverse('profiles:coaching'))
        messages.success(request, _('Link ended.'))
    else:
        raise Http404
    return redirect('profiles:coaching')


@login_required
@require_POST
def coach_sharing(request, pk):
    link = _my_link(request, pk)
    if request.user.pk != link.athlete_id or link.status not in CoachLink.ACTIVE:
        raise Http404
    form = SharingForm(request.POST, instance=link, prefix=f'l{link.pk}')
    if form.is_valid():
        form.save()
        messages.success(request, _('Sharing settings saved.'))
    return redirect(f"{reverse('profiles:coaching')}#link-{link.pk}")


# ====================================================================== цели
@login_required
@require_POST
def goal_add(request):
    form = GoalForm(request.POST, prefix='goal')
    if form.is_valid():
        goal = form.save(commit=False)
        goal.user = request.user
        goal.save()
        messages.success(request, _('Goal added.'))
    else:
        for field, errs in form.errors.items():
            for e in errs:
                messages.error(request, e)
    return redirect(f"{reverse('profiles:home')}?tab=goals")


@login_required
def goal_edit(request, pk):
    goal = get_object_or_404(TrainingGoal, pk=pk, user=request.user)
    form = GoalForm(request.POST or None, instance=goal, prefix='goal')
    if request.method == 'POST' and form.is_valid():
        form.save()
        messages.success(request, _('Saved.'))
        return redirect(f"{reverse('profiles:home')}?tab=goals")
    return render(request, 'profiles/goal_edit.html', {'form': form, 'goal': goal,
                                                       'profile': get_profile(request.user)})


@login_required
@require_POST
def goal_status(request, pk):
    goal = get_object_or_404(TrainingGoal, pk=pk, user=request.user)
    action = request.POST.get('action')
    if action == 'delete':
        goal.delete()
        messages.success(request, _('Goal deleted.'))
    elif action in TrainingGoal.Status.values:
        goal.status = action
        goal.achieved_at = timezone.now() if action == TrainingGoal.Status.ACHIEVED else None
        goal.save(update_fields=['status', 'achieved_at'])
    return redirect(f"{reverse('profiles:home')}?tab=goals")


# ====================================================================== уведомления
@login_required
def notifications(request):
    items = list(Notification.objects.filter(user=request.user)[:100])
    following = set(Follow.objects.filter(follower=request.user).values_list('following__username', flat=True))
    for n in items:
        n.text = notify.text(n.kind, n.params)
        n.follow_back = None
        username = (n.params or {}).get('username')
        if n.kind == Notification.Kind.FOLLOW and username and username not in following:
            other = User.objects.filter(username=username, is_active=True).first()
            if other and social.can_follow(request.user, other):
                n.follow_back = username
    return render(request, 'profiles/notifications.html', {'items': items,
                                                           'profile': get_profile(request.user)})


@login_required
@require_POST
def notifications_read(request):
    Notification.objects.filter(user=request.user, read_at__isnull=True).update(read_at=timezone.now())
    return redirect('profiles:notifications')


@login_required
def notification_open(request, pk):
    n = get_object_or_404(Notification, pk=pk, user=request.user)
    if n.read_at is None:
        n.read_at = timezone.now()
        n.save(update_fields=['read_at'])
    url = n.url if n.url.startswith('/') and not n.url.startswith('//') else reverse('profiles:notifications')
    return redirect(url)


# ====================================================================== аккаунт
@login_required
def export_data(request):
    """Все личные данные пользователя в JSON (без самих видеофайлов)."""
    u = request.user
    p = get_profile(u)
    fields = [f.name for f in Profile._meta.fields if f.name not in ('id', 'user', 'athlete')]
    data = {
        'exported_at': timezone.now().isoformat(),
        'account': {'username': u.username, 'first_name': u.first_name, 'last_name': u.last_name,
                    'email': u.email, 'date_joined': u.date_joined.isoformat()},
        'profile': {f: (getattr(p, f).name if f == 'avatar' else getattr(p, f)) for f in fields},
        'goals': list(TrainingGoal.objects.filter(user=u).values(
            'title', 'jump', 'target_clean', 'deadline', 'status', 'created_at', 'achieved_at')),
        'coach_links': [{'athlete': l.athlete.username, 'coach': l.coach.username, 'status': l.status,
                         'created_at': l.created_at, 'shares': {k: getattr(l, k) for k in (
                             'share_profile', 'share_stats', 'share_videos', 'share_goals', 'share_physical')}}
                        for l in CoachLink.objects.filter(Q(athlete=u) | Q(coach=u)).select_related('athlete', 'coach')],
        'videos': [{'title': v.title, 'uploaded': v.created_at, 'visibility': v.visibility,
                    'status': v.status, 'jump': getattr(getattr(v, 'report', None), 'recognized_jump', ''),
                    'verdict': getattr(getattr(v, 'report', None), 'verdict', ''),
                    'score': str(getattr(getattr(v, 'report', None), 'total', ''))}
                   for v in Video.objects.filter(owner=u).select_related('report')],
        'notes_written': list(CoachNote.objects.filter(author=u).values('video__title', 'text', 'created_at')),
        'notifications': list(Notification.objects.filter(user=u).values('kind', 'params', 'created_at', 'read_at')),
    }
    resp = HttpResponse(json.dumps(data, ensure_ascii=False, indent=2, default=str),
                        content_type='application/json; charset=utf-8')
    resp['Content-Disposition'] = f'attachment; filename="skivo-{u.username}.json"'
    return resp


@login_required
def delete_account(request):
    user = request.user
    form = DeleteAccountForm(request.POST or None, user=user)
    if request.method == 'POST' and form.is_valid():
        if user.is_superuser and User.objects.filter(is_superuser=True, is_active=True).count() <= 1:
            messages.error(request, _('You are the only administrator. Create another one first.'))
            return redirect('profiles:delete')
        logout(request)
        user.delete()   # видео, аватар и связи удаляет signals.cleanup_user_files + CASCADE
        messages.success(request, _('Your account and all its data have been deleted.'))
        return redirect('analyzer:list')
    return render(request, 'profiles/delete.html', {
        'form': form, 'profile': get_profile(user),
        'video_count': Video.objects.filter(owner=user).count()})
