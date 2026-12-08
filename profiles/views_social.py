"""Подписки и личные сообщения (мессенджер). Правила доступа — profiles/social.py."""
from __future__ import annotations

from datetime import timedelta

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.db import IntegrityError, transaction
from django.db.models import Count, Max, Q
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from . import notify, social
from .forms import MessageForm
from .models import Conversation, Follow, Message, Notification
from .views import _safe_next, get_profile

MAX_MESSAGES_PER_MINUTE = 20


def _wants_json(request) -> bool:
    return request.headers.get('X-Requested-With') == 'fetch'


# ====================================================================== подписки
@login_required
@require_POST
def follow(request, username):
    owner = get_object_or_404(User, username=username, is_active=True)
    back = _safe_next(request, reverse('profiles:view', args=[owner.username]))
    if not social.can_follow(request.user, owner):
        raise Http404
    try:
        with transaction.atomic():
            Follow.objects.create(follower=request.user, following=owner)
    except IntegrityError:
        return redirect(back)           # уже подписан — повторное нажатие ничего не меняет
    notify.send(owner, Notification.Kind.FOLLOW,
                {'name': get_profile(request.user).display_name, 'username': request.user.username},
                reverse('profiles:view', args=[request.user.username]))
    return redirect(back)


@login_required
@require_POST
def unfollow(request, username):
    owner = get_object_or_404(User, username=username)
    Follow.objects.filter(follower=request.user, following=owner).delete()
    return redirect(_safe_next(request, reverse('profiles:home')))


@login_required
@require_POST
def remove_follower(request, username):
    """Убрать подписчика из своего списка (он не получает уведомления об этом)."""
    other = get_object_or_404(User, username=username)
    Follow.objects.filter(follower=other, following=request.user).delete()
    return redirect(_safe_next(request, reverse('profiles:followers', args=[request.user.username])))


def _person(viewer, user, follows_ids):
    p = get_profile(user)
    return {'user': user, 'profile': p, 'visible': social.can_view_profile(viewer, user),
            'following': user.pk in follows_ids,
            'can_follow': user.pk not in follows_ids and social.can_follow(viewer, user)}


@login_required
def follow_list(request, username, which):
    owner = get_object_or_404(User, username=username, is_active=True)
    if not social.can_view_profile(request.user, owner):
        raise Http404
    if which == 'followers':
        users = User.objects.filter(following_set__following=owner, is_active=True)
    else:
        users = User.objects.filter(follower_set__follower=owner, is_active=True)
    users = users.select_related('profile').order_by('username')[:500]
    follows_ids = set(Follow.objects.filter(follower=request.user).values_list('following_id', flat=True))
    return render(request, 'profiles/follow_list.html', {
        'owner': owner, 'profile': get_profile(owner), 'which': which, 'own': owner == request.user,
        'people': [_person(request.user, u, follows_ids) for u in users],
        'counts': social.counts(owner),
    })


# ====================================================================== мессенджер
@login_required
def inbox(request):
    me = request.user
    convs = (Conversation.for_user(me).filter(messages__isnull=False)
             .annotate(last_at=Max('messages__created_at'),
                       unread=Count('messages', filter=Q(messages__read_at__isnull=True) & ~Q(messages__sender=me)))
             .select_related('user1__profile', 'user2__profile').order_by('-last_at')[:100])
    items = []
    for c in convs:
        last = c.messages.order_by('-created_at', '-pk').first()
        other = c.other(me)
        items.append({'conv': c, 'other': other, 'profile': get_profile(other), 'last': last,
                      'mine': last and last.sender_id == me.pk, 'unread': c.unread})
    query = request.GET.get('q', '').strip()
    found = []
    if query:
        candidates = (User.objects.filter(is_active=True).exclude(pk=me.pk)
                      .filter(Q(username__iexact=query) | Q(username__istartswith=query)
                              | Q(first_name__istartswith=query) | Q(last_name__istartswith=query))
                      .select_related('profile').order_by('username')[:30])
        # в поиске — только те, кому можно написать (закрытые профили не раскрываются)
        found = [{'user': u, 'profile': get_profile(u)} for u in candidates if social.can_message(me, u)][:10]
    return render(request, 'profiles/inbox.html', {'items': items, 'query': query, 'found': found,
                                                   'profile': get_profile(me)})


def _message_json(m, me):
    local = timezone.localtime(m.created_at)
    return {'id': m.pk, 'mine': m.sender_id == me.pk, 'text': m.text,
            'time': date_format(local, 'H:i'), 'date': date_format(local, 'SHORT_DATE_FORMAT')}


def _mark_read(conv, me):
    conv.messages.filter(read_at__isnull=True).exclude(sender=me).update(read_at=timezone.now())


@login_required
def thread(request, username):
    me = request.user
    other = get_object_or_404(User, username=username, is_active=True)
    if other == me:
        return redirect('chat:inbox')
    conv = Conversation.between(me, other)
    allowed = social.can_message(me, other)
    if conv is None and not allowed:
        raise Http404                   # не раскрываем, есть ли такой пользователь
    form = MessageForm(request.POST or None)
    if request.method == 'POST':
        error = None
        if not allowed:
            error = _('This person does not accept messages from you.')
        elif Message.objects.filter(sender=me, created_at__gte=timezone.now() - timedelta(minutes=1)) \
                .count() >= MAX_MESSAGES_PER_MINUTE:
            error = _('You are sending messages too fast. Wait a minute.')
        elif not form.is_valid():
            error = _('Write a message of up to 2000 characters.')
        if error is None:
            with transaction.atomic():
                conv = Conversation.between(me, other, create=True)
                msg = Message.objects.create(conversation=conv, sender=me, text=form.cleaned_data['text'])
                conv.updated_at = msg.created_at
                conv.save(update_fields=['updated_at'])
            if _wants_json(request):
                return JsonResponse({'ok': True, 'message': _message_json(msg, me)})
            return redirect('chat:thread', username=other.username)
        if _wants_json(request):
            return JsonResponse({'ok': False, 'error': error}, status=400)
        messages.error(request, error)
    items = []
    if conv:
        _mark_read(conv, me)
        items = list(conv.messages.order_by('-created_at', '-pk')[:200])[::-1]
    return render(request, 'profiles/thread.html', {
        'other': other, 'other_profile': get_profile(other), 'items': items, 'form': form,
        'allowed': allowed, 'visible': social.can_view_profile(me, other),
        'profile': get_profile(me), 'last_id': items[-1].pk if items else 0,
    })


@login_required
def poll(request, username):
    """Новые сообщения беседы после ?after=<id> (страница опрашивает раз в несколько секунд)."""
    me = request.user
    other = get_object_or_404(User, username=username, is_active=True)
    conv = Conversation.between(me, other)
    if conv is None:
        return JsonResponse({'messages': []})
    try:
        after = int(request.GET.get('after', 0))
    except ValueError:
        after = 0
    new = list(conv.messages.filter(pk__gt=after).order_by('created_at', 'pk')[:100])
    _mark_read(conv, me)
    return JsonResponse({'messages': [_message_json(m, me) for m in new]})


@login_required
def unread_count(request):
    return JsonResponse({'messages': social.unread_messages(request.user),
                         'notifications': Notification.objects.filter(user=request.user,
                                                                      read_at__isnull=True).count()})



# ====================================================================== лента и обзор
FEED_PAGE = 20


def _feed_items(viewer, videos):
    """Карточки ленты: автор, видео, метка прыжка (как на плитках профиля)."""
    from . import tiles
    out = []
    for t in tiles.video_tiles(videos):
        v = t['video']
        profile = get_profile(v.owner)
        out.append({**t, 'owner': v.owner, 'profile': profile,
                    'author_visible': social.can_view_profile(viewer, v.owner),
                    'src': v.skeleton or v.slowed or v.original})
    return out


def _page(request, qs):
    try:
        page = max(1, int(request.GET.get('page', 1)))
    except ValueError:
        page = 1
    items = list(qs[(page - 1) * FEED_PAGE: page * FEED_PAGE + 1])
    return items[:FEED_PAGE], page, len(items) > FEED_PAGE


@login_required
def feed(request):
    """Главная: все видео «для всех» (любых авторов) + видео тех, на кого я подписан, которые мне
    видны (в т.ч. «для подписчиков»). Права и «скрыть от…» — analyzer.permissions.visible_videos."""
    from analyzer.models import Video
    from analyzer.permissions import visible_videos
    me = request.user
    followed = list(Follow.objects.filter(follower=me).values_list('following_id', flat=True))
    base = Video.objects.filter(status=Video.Status.DONE, owner__isnull=False, owner__is_active=True) \
        .filter(Q(visibility=Video.Visibility.PUBLIC) | Q(owner_id__in=followed))
    qs = visible_videos(me, base).select_related('report', 'owner__profile').order_by('-created_at')
    videos, page, more = _page(request, qs)
    counts = social.counts(me)
    # пока ни на кого не подписан — подсказываем, кого добавить (вверху ленты или вместо неё)
    suggestions = _suggestions(me) if page == 1 and not counts['following'] else []
    return render(request, 'profiles/feed.html', {
        'items': _feed_items(me, videos), 'page': page, 'more': more, 'counts': counts,
        'suggestions': suggestions, 'profile': get_profile(me),
    })


def _suggestions(me, limit=8):
    """Кого добавить: открытые профили с недавними публичными видео (сначала — с большим числом)."""
    from analyzer.models import Video
    already = set(Follow.objects.filter(follower=me).values_list('following_id', flat=True)) | {me.pk}
    owners = (Video.objects.filter(visibility=Video.Visibility.PUBLIC, status=Video.Status.DONE,
                                   owner__isnull=False, owner__is_active=True)
              .exclude(owner_id__in=already).values('owner_id').annotate(n=Count('id')).order_by('-n')[:40])
    users = {u.pk: u for u in User.objects.filter(pk__in=[o['owner_id'] for o in owners]).select_related('profile')}
    out = []
    for o in owners:
        u = users.get(o['owner_id'])
        if u and social.can_follow(me, u):
            out.append({'user': u, 'profile': get_profile(u), 'videos': o['n']})
        if len(out) >= limit:
            break
    return out


def _people_search(me, query, limit=12):
    candidates = (User.objects.filter(is_active=True).exclude(pk=me.pk)
                  .filter(Q(username__istartswith=query) | Q(first_name__istartswith=query)
                          | Q(last_name__istartswith=query))
                  .select_related('profile').order_by('username')[:60])
    follows_ids = set(Follow.objects.filter(follower=me).values_list('following_id', flat=True))
    return [_person(me, u, follows_ids) for u in candidates if social.can_view_profile(me, u)][:limit]


@login_required
def explore(request):
    """Обзор: публичные прыжки всех (кроме своих), поиск людей с открытым профилем."""
    from analyzer.models import Video
    from analyzer.permissions import visible_videos
    me = request.user
    query = request.GET.get('q', '').strip()
    qs = (visible_videos(me, Video.objects.filter(visibility=Video.Visibility.PUBLIC, status=Video.Status.DONE,
                                                  owner__isnull=False, owner__is_active=True))
          .exclude(owner=me).select_related('report', 'owner__profile').order_by('-created_at'))
    jump = request.GET.get('jump', '').strip()
    if jump:
        qs = qs.filter(Q(report__recognized_jump=jump) | Q(report__recognized_jump='', declared_jump=jump))
    videos, page, more = _page(request, qs)
    from . import tiles
    return render(request, 'profiles/explore.html', {
        'query': query, 'people': _people_search(me, query) if query else [],
        'tiles': tiles.video_tiles(videos), 'page': page, 'more': more, 'jump': jump,
        'jumps': ['1A', '2T', '2S', '2Lo', '2F', '2Lz', '2A', '3T', '3S', '3Lo', '3F', '3Lz', '3A'],
        'profile': get_profile(me),
    })


# ====================================================================== «скрыть мои видео от…»
@login_required
def hidden_viewers(request):
    """Список людей, которым не показываются мои видео. Им об этом не сообщается."""
    from .models import HiddenViewer
    me = request.user
    if request.method == 'POST':
        action = request.POST.get('action')
        other = User.objects.filter(username__iexact=request.POST.get('username', '').strip(),
                                    is_active=True).exclude(pk=me.pk).first()
        if other is None:
            messages.error(request, _('No user with this username.'))
        elif action == 'hide':
            HiddenViewer.objects.get_or_create(owner=me, viewer=other)
            messages.success(request, _('%(name)s will no longer see your videos.') % {
                'name': get_profile(other).display_name})
        elif action == 'show':
            HiddenViewer.objects.filter(owner=me, viewer=other).delete()
            messages.success(request, _('%(name)s can see your videos again.') % {
                'name': get_profile(other).display_name})
        return redirect('profiles:hidden_viewers')
    hidden = list(HiddenViewer.objects.filter(owner=me).select_related('viewer__profile'))
    hidden_ids = {h.viewer_id for h in hidden}
    followers = (User.objects.filter(following_set__following=me, is_active=True)
                 .exclude(pk__in=hidden_ids).select_related('profile').order_by('username')[:300])
    return render(request, 'profiles/hidden_viewers.html', {
        'hidden': [{'user': h.viewer, 'profile': get_profile(h.viewer)} for h in hidden],
        'followers': [{'user': u, 'profile': get_profile(u)} for u in followers],
        'profile': get_profile(me),
    })
