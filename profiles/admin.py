from django.contrib import admin, messages
from django.utils import timezone

from .models import CoachLink, Conversation, Follow, Notification, Profile, TrainingGoal


@admin.register(Profile)
class ProfileAdmin(admin.ModelAdmin):
    list_display = ('user', 'role', 'discipline', 'rank', 'profile_visibility', 'onboarding', 'created_at')
    list_filter = ('role', 'discipline', 'profile_visibility', 'onboarding')
    search_fields = ('user__username', 'user__first_name', 'user__last_name', 'user__email')
    readonly_fields = ('guardian_consent_at', 'age_verified_at', 'guardian_verified_at', 'created_at', 'updated_at')
    actions = ['verify_age', 'verify_guardian', 'revoke_verification']

    def get_actions(self, request):
        actions = super().get_actions(request)
        if not request.user.is_superuser:
            for name in self.actions:
                actions.pop(name, None)
        return actions

    @admin.action(description='Confirm independently checked age (only after manual review)')
    def verify_age(self, request, queryset):
        if not request.user.is_superuser:
            return
        rows = queryset.filter(birth_date__isnull=False, birth_date__lte=timezone.localdate())
        count = rows.update(age_verified_at=timezone.now())
        self.message_user(request, f'Age confirmed for {count} profile(s).', messages.SUCCESS)

    @admin.action(description='Confirm independently checked guardian consent (only after manual review)')
    def verify_guardian(self, request, queryset):
        if not request.user.is_superuser:
            return
        count = 0
        for p in queryset:
            if p.age_verified and p.is_minor and p.guardian_consent_at and p.guardian_name and p.guardian_email:
                p.guardian_verified_at = timezone.now()
                p.save(update_fields=['guardian_verified_at'])
                count += 1
        self.message_user(request, f'Guardian consent confirmed for {count} profile(s).', messages.SUCCESS)

    @admin.action(description='Revoke age and guardian verification')
    def revoke_verification(self, request, queryset):
        if not request.user.is_superuser:
            return
        count = queryset.update(age_verified_at=None, guardian_verified_at=None)
        self.message_user(request, f'Verification revoked for {count} profile(s).', messages.WARNING)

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
