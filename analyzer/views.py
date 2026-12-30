from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import redirect_to_login
from django.db.models import Count, Q
from django.http import FileResponse, Http404, HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import get_language
from django.utils.translation import gettext as _
from django.views.decorators.http import require_GET, require_POST

from . import attempts, presenters
from .forms import ReprocessForm, VideoEditForm, VideoUploadForm
from .models import CoachNote, JumpReport, Observation, Video
from .security import account_ready, access_message, take_quota
from .permissions import can_edit, can_manage_video, can_view_video, visible_videos
from .services import pipeline, scoring
from .services.assessment import observations as obs_mod
from .services.assessment.knowledge import ERRORS


def _visible_video(request, pk, qs=None):
    """Видео по pk, если посетитель может его видеть; иначе 404 (не раскрываем существование)."""
    video = get_object_or_404(Video.objects.all() if qs is None else qs, pk=pk)
    if not can_view_video(request.user, video):
        raise Http404
    return video


def _managed_video(request, pk):
    video = _visible_video(request, pk)
    if not can_manage_video(request.user, video):
        raise Http404
    return video


def _handle_upload(request):
    """Форма загрузки: (форма, ответ-перенаправление после успешной загрузки или None)."""
    user = request.user if request.user.is_authenticated else None
    if request.method != 'POST':
        return VideoUploadForm(user=user), None
    if not user:
        return None, redirect_to_login(request.get_full_path(), settings.LOGIN_URL)
    if not account_ready(user):
        messages.error(request, access_message())
        return None, redirect('profiles:settings')
    if not take_quota(user, 'video', 3600, 6, 30):
        return None, HttpResponseForbidden(_('Upload limit reached. Please try again later.'), status=429)
    form = VideoUploadForm(request.POST, request.FILES, user=user)
    if form.is_valid():
        video = form.save()
        if not pipeline.start_processing(video.pk):
            video.status = Video.Status.FAILED
            video.error_message = 'Processing capacity reached. Retry later.'
            video.save(update_fields=['status', 'error_message'])
            messages.warning(request, _('Processing capacity reached. Retry later.'))
            return form, redirect('analyzer:detail', pk=video.pk)
        messages.success(request, _('“%(title)s” uploaded, processing started.') % {'title': video.title})
        return form, redirect('analyzer:detail', pk=video.pk)
    return form, None


@login_required
def video_upload(request):
    """Отдельная страница загрузки («+» в меню)."""
    if not account_ready(request.user):
        messages.error(request, access_message())
        return redirect('profiles:settings')
    form, done = _handle_upload(request)
    return done or render(request, 'analyzer/video_upload.html', {'form': form})


def video_list(request):
    """Менеджмент видео + форма загрузки. Гость на «/» видит приветственную страницу."""
    user = request.user if request.user.is_authenticated else None
    if user is None and request.method == 'GET':
        return render(request, 'analyzer/landing.html')
    form, done = _handle_upload(request)
    if done:
        return done

    videos = visible_videos(request.user, Video.objects.select_related('report', 'athlete', 'owner')
                            .annotate(n_errors=Count('report__errors')))
    mine = bool(user and request.GET.get('mine'))
    if mine:
        videos = videos.filter(owner=user)
    q = request.GET.get('q', '').strip()
    if q:
        videos = videos.filter(Q(title__icontains=q) | Q(athlete__name__icontains=q))
    status = request.GET.get('status')
    if status:
        videos = videos.filter(status=status)
    return render(request, 'analyzer/video_list.html', {
        'form': form, 'videos': videos, 'q': q, 'status': status, 'mine': mine,
        'statuses': Video.Status.choices,
    })


def _float(value):
    try:
        return round(float(str(value).replace(',', '.')), 3)
    except (TypeError, ValueError):
        return None


def video_detail(request, pk):
    video = _visible_video(request, pk, Video.objects.select_related('athlete', 'owner'))
    pipeline.mark_if_interrupted(video)
    report = JumpReport.objects.filter(video=video).prefetch_related('errors').first()
    min_conf = settings.ANALYZER.get('MIN_ERROR_CONFIDENCE', 0.6)
    errors = presenters.error_views(report, min_conf) if report else []
    timeline, air_span = [], None
    if report and video.duration:
        for e in errors:
            timeline.append({
                'id': e.pk, 'title': e.title, 'severity': e.severity,
                'left': 100 * e.start / video.duration,
                'width': max(0.8, 100 * (e.end - e.start) / video.duration),
            })
        for i, el in enumerate(presenters.element_views(report)):
            timeline.append({
                'id': f'el{i}', 'title': el['title'], 'severity': 'element',
                'left': 100 * el['start'] / video.duration,
                'width': max(0.8, 100 * (el['end'] - el['start']) / video.duration),
                'start': el['start'], 'end': el['end'],
            })
        if report.takeoff_time is not None and report.landing_time is not None:
            air_span = {'left': 100 * report.takeoff_time / video.duration,
                        'width': 100 * (report.landing_time - report.takeoff_time) / video.duration}
    # Данные для HTML-оверлея поверх видео (время, фаза, ошибка) — на языке посетителя
    overlay = {
        'phases': report.phases if report else {},
        'phaseLabels': presenters.phase_labels(),
        'errors': [{'start': e.start, 'end': e.end, 'title': e.title} for e in errors],
        'elements': presenters.element_views(report) if report else [],
        'fps': video.fps,
        'text': {
            'realTime': _('s real time'), 'videoTime': _('s of video'),
            'phase': _('phase'), 'frame': _('source frame'),
            'slow': _('slow motion ×%(factor)s') % {'factor': f'{video.slowmo_factor:g}'},
        },
    }

    # --- окошко «Разбор / История / Заметки» ---------------------------------------
    code = attempts.jump_code(video, report)
    kind, revs = attempts.split_code(code)
    ref_id = _int(request.GET.get('ref'))
    viewer = request.user
    results, refs = attempts.observations_for(video, report, ref_id, viewer=viewer)
    metrics = report.metrics if report else {}
    recommendation = video.notes_list.filter(is_recommendation=True).order_by('-updated_at').first()
    f_kind = request.GET.get('kind', kind)
    f_revs = request.GET.get('revs', revs)
    rows, rep = attempts.history(video, f_kind or None, f_revs or None, viewer=viewer)
    repeat_items = presenters.repeats_view(rep)
    show_repeat = request.GET.get('repeat')
    if show_repeat:
        chosen = next((r for r in repeat_items if r['key'] == show_repeat), None)
        if chosen:
            rows = [row for row in rows if row['video'].pk in chosen['attempts']]
    for row in rows:
        row['flagged_titles'] = [presenters.OBSERVATION_TEXTS[x.key][1] for x in row['flagged']]
    successful_choices = [v for v, _a in attempts.successful_refs(video, code, viewer=viewer)]
    all_codes = sorted({attempts.jump_code(v, attempts._safe_report(v))
                        for v in attempts.athlete_attempts(video, viewer)} - {''})

    return render(request, 'analyzer/video_detail.html', {
        'video': video, 'report': report, 'errors': errors, 'factor': video.slowmo_factor,
        'assistant_video': video if report else None,   # чат может приложить измерения
        'timeline': timeline, 'air_span': air_span, 'overlay': overlay,
        'reprocess_form': ReprocessForm(instance=video),
        'metrics': presenters.metric_rows(report) if report else [],
        'summary': presenters.summary(report) if report else '',
        'strengths': presenters.notes(report.strengths) if report else [],
        'warnings': presenters.notes(report.warnings) if report else [],
        'recognition': presenters.recognition_view(report) if report else None,
        'elements': presenters.element_views(report) if report else [],
        # разбор
        'tab': request.GET.get('tab', 'analysis'),
        'tip': presenters.tip_view(results, metrics, refs, recommendation),
        'phases_view': presenters.obs_by_phase(results, metrics, refs),
        'refs': refs, 'ref_id': ref_id, 'successful_choices': successful_choices,
        'state_choices': Observation.State.choices,
        # история
        'history_rows': rows, 'repeat_items': repeat_items, 'enough_data': rep['enough_data'],
        'show_repeat': show_repeat, 'f_kind': f_kind, 'f_revs': f_revs,
        'kinds': [(k, scoring.JUMP_NAMES[k]) for k in scoring.JUMP_NAMES],
        'all_codes': all_codes, 'jump_code': code,
        # заметки
        'notes_list': video.notes_list.select_related('author'),
        'can_edit': can_edit(request, video=video),
        'can_manage': can_manage_video(request.user, video),
        'takeoff_s': video.takeoff_s,
    })


def _int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _back(video, tab, anchor=''):
    from django.urls import reverse
    return redirect(f"{reverse('analyzer:detail', args=[video.pk])}?tab={tab}{anchor}")


@require_POST
def observation_mark(request, pk, key):
    """Ручная отметка параметра: состояние («Плохо видно» и т.п.), вывод, причина, момент."""
    video = _visible_video(request, pk)
    if not can_edit(request, video=video):
        return HttpResponseForbidden()
    if key not in obs_mod.BY_KEY:
        raise Http404
    if request.POST.get('action') == 'clear':
        Observation.objects.filter(video=video, key=key).delete()
        return _back(video, 'analysis', f'#obs-{key}')
    state = request.POST.get('state', '')
    if state not in dict(Observation.State.choices):
        state = ''
    flagged = {'yes': True, 'no': False}.get(request.POST.get('flagged'))
    Observation.objects.update_or_create(video=video, key=key, defaults={
        'state': state, 'flagged': flagged if state in ('', 'evaluated') else None,
        'reason': request.POST.get('reason', '')[:200],
        'time_s': _float(request.POST.get('time_s')),
        'updated_by': request.user if request.user.is_authenticated else None,
    })
    return _back(video, 'analysis', f'#obs-{key}')


@require_POST
def note_create(request, pk):
    video = _visible_video(request, pk)
    if not can_edit(request, video=video):
        return HttpResponseForbidden()
    text = request.POST.get('text', '').strip()
    if text:
        CoachNote.objects.create(
            video=video, text=text, time_s=_float(request.POST.get('time_s')),
            is_recommendation=bool(request.POST.get('is_recommendation')),
            author=request.user if request.user.is_authenticated else None,
            author_name='' if request.user.is_authenticated else request.POST.get('author_name', '')[:150])
    return _back(video, 'notes', '#notes')


@require_POST
def note_update(request, note_id):
    note = get_object_or_404(CoachNote.objects.select_related('video'), pk=note_id)
    if not can_view_video(request.user, note.video):
        raise Http404
    if not can_edit(request, note, video=note.video):
        return HttpResponseForbidden()
    if request.POST.get('action') == 'delete':
        note.delete()
    else:
        text = request.POST.get('text', '').strip()
        if text:
            note.text = text
            if 'time_s' in request.POST:
                note.time_s = _float(request.POST.get('time_s'))
            note.is_recommendation = bool(request.POST.get('is_recommendation'))
            note.save()
    return _back(note.video, 'notes', '#notes')


@require_POST
def takeoff_mark(request, pk):
    """Ручная отметка отрыва (первый кадр, где оба конька в воздухе), сек. исходного видео."""
    video = _visible_video(request, pk)
    if not can_edit(request, video=video):
        return HttpResponseForbidden()
    video.takeoff_manual_s = None if request.POST.get('action') == 'clear' else _float(request.POST.get('time_s'))
    video.save(update_fields=['takeoff_manual_s'])
    nxt = request.POST.get('next', '')
    if nxt.startswith('/'):
        return redirect(nxt)
    return _back(video, 'analysis')


def _player_meta(video):
    if video is None:
        return None
    f, factor = video.video_for_player
    return {'id': video.pk, 'title': str(video.title), 'url': f.url if f else '', 'factor': factor,
            'fps': video.fps, 'duration': video.duration, 'takeoff': video.takeoff_s,
            'takeoff_manual': video.takeoff_manual_s is not None}


def compare_view(request, pk):
    """Две попытки рядом, синхронизация по отрыву (время каждого исходного видео)."""
    video = _visible_video(request, pk, Video.objects.select_related('athlete'))
    report = attempts._safe_report(video)
    code = attempts.jump_code(video, report)
    other = None
    other_id = _int(request.GET.get('with'))
    if other_id:
        other = _visible_video(request, other_id, Video.objects.select_related('athlete'))
    same, other_jumps, others = attempts.compare_candidates(video, code, viewer=request.user)
    rows = presenters.compare_rows(video, other, request.user) if other else []
    return render(request, 'analyzer/compare.html', {
        'video': video, 'other': other, 'code': code,
        'same': same, 'other_jumps': other_jumps, 'others': others,
        'players': {'a': _player_meta(video), 'b': _player_meta(other)},
        'pair': [('a', video), ('b', other)], 'ui_text': {'s': _('s')},
        'rows': rows, 'can_edit': can_edit(request, video=video),
    })


def report_chart(request, pk):
    """PNG-графики на языке запроса (рендер по первому запросу, затем из кэша)."""
    report = get_object_or_404(JumpReport.objects.prefetch_related('errors').select_related('video'),
                               video_id=pk)
    if not can_view_video(request.user, report.video):
        raise Http404
    if not report.series:
        raise Http404
    path = pipeline.chart_path(report, get_language())
    return FileResponse(open(path, 'rb'), content_type='image/png')


@require_GET
def video_status(request, pk):
    video = _visible_video(request, pk)
    pipeline.mark_if_interrupted(video)
    return JsonResponse({
        'status': video.status, 'status_label': str(video.get_status_display()),
        'progress': video.progress, 'done': not video.is_processing,
        'error': str(_('Video processing failed. Try a supported, shorter video.')) if video.error_message else '',
    })


def video_edit(request, pk):
    video = _managed_video(request, pk)
    form = VideoEditForm(request.POST or None, instance=video)
    if request.method == 'POST' and form.is_valid():
        form.save()
        messages.success(request, _('Saved.'))
        return redirect('analyzer:detail', pk=pk)
    return render(request, 'analyzer/video_edit.html', {'video': video, 'form': form})


@require_POST
def video_reprocess(request, pk):
    video = _managed_video(request, pk)
    if not account_ready(request.user):
        messages.error(request, access_message())
        return redirect('profiles:settings')
    if not take_quota(request.user, 'video', 3600, 6, 30):
        return HttpResponseForbidden(_('Processing limit reached. Please try again later.'), status=429)
    if video.is_processing and video.status != Video.Status.UPLOADED:
        messages.warning(request, _('The video is already being processed.'))
        return redirect('analyzer:detail', pk=pk)
    form = ReprocessForm(request.POST, instance=video)
    if form.is_valid():
        video = form.save(commit=False)
        video.status, video.progress, video.error_message = Video.Status.UPLOADED, 0, ''
        video.save()
        if pipeline.start_processing(video.pk):
            messages.success(request, _('Reprocessing started.'))
        else:
            video.status = Video.Status.FAILED
            video.error_message = 'Processing capacity reached. Retry later.'
            video.save(update_fields=['status', 'error_message'])
            messages.warning(request, _('Processing capacity reached. Retry later.'))
    else:
        messages.error(request, _('Check the parameters: %(errors)s') % {
            'errors': form.errors.as_text()})
    return redirect('analyzer:detail', pk=pk)


def video_delete(request, pk):
    video = _managed_video(request, pk)
    if request.method == 'POST':
        title = video.title
        video.delete()
        messages.success(request, _('“%(title)s” deleted together with its results.') % {
            'title': title})
        return redirect('analyzer:list')
    return render(request, 'analyzer/video_confirm_delete.html', {'video': video})


def error_reference(request):
    """Справочник ошибок: GOE, типичные причины и советы."""
    return render(request, 'analyzer/errors_reference.html', {'errors': ERRORS.items()})
