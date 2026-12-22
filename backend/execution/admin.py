from django.contrib import admin

from .models import ExecutionRecord, FocusBlock


@admin.register(ExecutionRecord)
class ExecutionRecordAdmin(admin.ModelAdmin):
    list_display = ("reported_at", "task", "kind", "result", "actual_minutes", "workspace")
    list_filter = ("kind", "result", "duration_source")
    search_fields = ("task__title", "workspace__name")
    readonly_fields = tuple(field.name for field in ExecutionRecord._meta.fields)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(FocusBlock)
class FocusBlockAdmin(admin.ModelAdmin):
    list_display = ("scheduled_start", "task", "status", "timezone_name", "workspace")
    list_filter = ("status", "source", "timezone_name")
    search_fields = ("task__title", "workspace__name")
    readonly_fields = tuple(field.name for field in FocusBlock._meta.fields)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
