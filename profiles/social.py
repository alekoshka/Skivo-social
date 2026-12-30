"""Подписки и личные сообщения: кто кого видит, на кого можно подписаться и кому написать.

Правила (одно место для вьюх, шаблонов и тестов):
- профиль виден: свой; публичный; при принятой связи тренер ↔ спортсмен (в любую сторону);
- подписка — без одобрения, если профиль виден; доступа к закрытому она не даёт;
- несовершеннолетний без согласия родителя (`Profile.restricted`) не подписывается, на него не
  подписываются и с ним не переписываются — как с тренерами и ИИ;
- написать можно, если получатель разрешил (`messages_from`): «все, кто видит мой профиль» (а также
  те, на кого я подписан, и те, кому я уже писал) / «только те, на кого я подписан» / «никто».
"""
from __future__ import annotations

from django.db.models import Q

from .models import CoachLink, Conversation, Follow, Message, Profile


def _profile(user) -> Profile:
    return Profile.objects.get_or_create(user=user)[0]


def linked(a, b) -> bool:
    if _profile(a).restricted or _profile(b).restricted:
        return False
    return CoachLink.objects.filter(Q(athlete=a, coach=b) | Q(athlete=b, coach=a),
                                    status=CoachLink.Status.ACCEPTED).exists()


def can_view_profile(viewer, owner) -> bool:
    if not (viewer and viewer.is_authenticated) or not owner.is_active:
        return False
    if viewer.pk == owner.pk:
        return True
    if _profile(owner).effective_profile_visibility == Profile.Visibility.PUBLIC:
        return True
    return linked(viewer, owner)


def is_following(a, b) -> bool:
    return Follow.objects.filter(follower=a, following=b).exists()


def can_follow(viewer, owner) -> bool:
    if viewer.pk == owner.pk or _profile(viewer).restricted or _profile(owner).restricted:
        return False
    return can_view_profile(viewer, owner)


def can_message(sender, recipient) -> bool:
    if not (sender.is_authenticated and recipient.is_active) or sender.pk == recipient.pk:
        return False
    sp, rp = _profile(sender), _profile(recipient)
    if sp.restricted or rp.restricted or rp.messages_from == 'nobody':
        return False
    if is_following(recipient, sender):
        return True
    if rp.messages_from == 'following':
        return False
    if can_view_profile(sender, recipient):
        return True
    # получатель сам писал отправителю — ответ разрешён
    conv = Conversation.between(sender, recipient)
    return bool(conv and conv.messages.filter(sender=recipient).exists())


def counts(user) -> dict:
    return {'followers': Follow.objects.filter(following=user).count(),
            'following': Follow.objects.filter(follower=user).count()}


def unread_messages(user) -> int:
    return Message.objects.filter(conversation__in=Conversation.for_user(user), read_at__isnull=True) \
        .exclude(sender=user).count()
