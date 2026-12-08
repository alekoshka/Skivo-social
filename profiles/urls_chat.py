"""Мессенджер: /messages/ (пространство имён chat)."""
from django.urls import path

from . import views_social

app_name = 'chat'

urlpatterns = [
    path('', views_social.inbox, name='inbox'),
    path('unread/', views_social.unread_count, name='unread'),
    path('<str:username>/', views_social.thread, name='thread'),
    path('<str:username>/poll/', views_social.poll, name='poll'),
]
