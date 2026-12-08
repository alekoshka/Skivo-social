"""Лента подписок и обзор публичных прыжков (пространство имён social)."""
from django.urls import path

from . import views_social

app_name = 'social'

urlpatterns = [
    path('feed/', views_social.feed, name='feed'),
    path('explore/', views_social.explore, name='explore'),
]
