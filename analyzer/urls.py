from django.urls import path

from . import views, views_assistant

app_name = 'analyzer'

urlpatterns = [
    path('assistant/history/', views_assistant.assistant_history, name='assistant_history'),
    path('assistant/send/', views_assistant.assistant_send, name='assistant_send'),
    path('assistant/reset/', views_assistant.assistant_reset, name='assistant_reset'),
    path('assistant/job/<int:pk>/', views_assistant.assistant_job, name='assistant_job'),
    path('', views.video_list, name='list'),
    path('upload/', views.video_upload, name='upload'),
    path('videos/<int:pk>/', views.video_detail, name='detail'),
    path('videos/<int:pk>/status/', views.video_status, name='status'),
    path('videos/<int:pk>/chart.png', views.report_chart, name='chart'),
    path('videos/<int:pk>/edit/', views.video_edit, name='edit'),
    path('videos/<int:pk>/reprocess/', views.video_reprocess, name='reprocess'),
    path('videos/<int:pk>/delete/', views.video_delete, name='delete'),
    path('videos/<int:pk>/compare/', views.compare_view, name='compare'),
    path('videos/<int:pk>/takeoff/', views.takeoff_mark, name='takeoff'),
    path('videos/<int:pk>/observations/<str:key>/', views.observation_mark, name='observation'),
    path('videos/<int:pk>/notes/', views.note_create, name='note_create'),
    path('notes/<int:note_id>/', views.note_update, name='note_update'),
    path('errors/', views.error_reference, name='errors'),
]
