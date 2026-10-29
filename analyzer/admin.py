from django.contrib import admin

from .models import JumpError, JumpReport, Video


@admin.register(Video)
class VideoAdmin(admin.ModelAdmin):
    list_display = ('title', 'athlete', 'declared_jump', 'slowmo_factor', 'interpolation',
                    'slowmo_engine', 'status', 'progress', 'created_at')
    list_filter = ('status', 'declared_jump', 'interpolation')
    search_fields = ('title', 'athlete__name')
    readonly_fields = ('fps', 'frame_count', 'width', 'height', 'duration', 'error_message',
                       'created_at', 'updated_at')


class JumpErrorInline(admin.TabularInline):
    model = JumpError
    extra = 0
    fields = ('code', 'severity', 'start_time', 'end_time', 'goe_reduction', 'confidence', 'detail')


@admin.register(JumpReport)
class JumpReportAdmin(admin.ModelAdmin):
    list_display = ('video', 'declared_jump', 'executed_jump', 'info_marks', 'base_value', 'goe',
                    'deductions', 'total', 'verdict')
    list_filter = ('verdict',)
    inlines = [JumpErrorInline]


@admin.register(JumpError)
class JumpErrorAdmin(admin.ModelAdmin):
    list_display = ('code', 'report', 'severity', 'start_time', 'goe_reduction', 'confidence')
    list_filter = ('code', 'severity')
