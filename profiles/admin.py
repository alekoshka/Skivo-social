from django.contrib import admin

from .models import CoachLink, Conversation, Follow, Notification, Profile, TrainingGoal


@admin.register(Profile)
class ProfileAdmin(admin.ModelAdmin):
    list_display = ('user', 'role', 'discipline', 'rank', 'profile_visibility', 'onboarding', 'created_at')
    list_filter = ('role', 'discipline', 'profile_visibility', 'onboarding')
    search_fields = ('user__username', 'user__first_name', 'user__last_name', 'user__email')
    readonly_fields = ('guardian_consent_at', 'created_at', 'updated_at')
    raw_id_fields = ('user', 'athlete')


@admin.register(CoachLink)
class CoachLinkAdmin(admin.ModelAdmin):
    list_display = ('athlete', 'coach', 'status', 'initiated_by', 'created_at', 'responded_at')
    list_filter = ('status',)
    search_fields = ('athlete__username', 'coach__username')
    raw_id_fields = ('athlete', 'coach', 'initiated_by')


@admin.register(TrainingGoal)
class TrainingGoalAdmin(admin.ModelAdmin):
    list_display = ('title', 'user', 'jump', 'target_clean', 'deadline', 'status')
    list_filter = ('status',)
    raw_id_fields = ('user',)


@admin.register(Notification)
class NotificationAdmin(admin.ModelAdmin):
    list_display = ('user', 'kind', 'created_at', 'read_at')
    list_filter = ('kind',)
    raw_id_fields = ('user',)


@admin.register(Follow)
class FollowAdmin(admin.ModelAdmin):
    list_display = ('follower', 'following', 'created_at')
    search_fields = ('follower__username', 'following__username')
    raw_id_fields = ('follower', 'following')


@admin.register(Conversation)
class ConversationAdmin(admin.ModelAdmin):
    # тексты переписки в админке не показываем — только факт беседы
    list_display = ('user1', 'user2', 'created_at', 'updated_at')
    search_fields = ('user1__username', 'user2__username')
    raw_id_fields = ('user1', 'user2')
