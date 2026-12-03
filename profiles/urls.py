from django.urls import path

from . import views, views_social

app_name = 'profiles'

urlpatterns = [
    path('', views.home, name='home'),
    path('u/<str:username>/', views.view_profile, name='view'),
    path('u/<str:username>/followers/', views_social.follow_list, {'which': 'followers'}, name='followers'),
    path('u/<str:username>/following/', views_social.follow_list, {'which': 'following'}, name='following'),
    path('u/<str:username>/follow/', views_social.follow, name='follow'),
    path('u/<str:username>/unfollow/', views_social.unfollow, name='unfollow'),
    path('u/<str:username>/remove-follower/', views_social.remove_follower, name='remove_follower'),
    path('welcome/', views.onboarding, name='onboarding'),
    path('welcome/<str:step>/', views.onboarding, name='onboarding_step'),
    path('edit/', views.edit_profile, name='edit'),
    path('check-email/', views.check_email, name='check_email'),
    path('username-check/', views.username_check, name='username_check'),
    path('settings/', views.settings_view, name='settings'),
    path('settings/hidden/', views_social.hidden_viewers, name='hidden_viewers'),
    path('avatar/', views.avatar_upload, name='avatar_upload'),
    path('avatar/remove/', views.avatar_remove, name='avatar_remove'),
    path('guardian/', views.guardian, name='guardian'),
    path('coaching/', views.coaching, name='coaching'),
    path('coaching/request/', views.coach_request, name='coach_request'),
    path('coaching/<int:pk>/sharing/', views.coach_sharing, name='coach_sharing'),
    path('coaching/<int:pk>/<str:action>/', views.coach_respond, name='coach_respond'),
    path('goals/add/', views.goal_add, name='goal_add'),
    path('goals/<int:pk>/edit/', views.goal_edit, name='goal_edit'),
    path('goals/<int:pk>/status/', views.goal_status, name='goal_status'),
    path('notifications/', views.notifications, name='notifications'),
    path('notifications/read/', views.notifications_read, name='notifications_read'),
    path('notifications/<int:pk>/', views.notification_open, name='notification_open'),
    path('export/', views.export_data, name='export'),
    path('delete/', views.delete_account, name='delete'),
]
