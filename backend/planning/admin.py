from django.contrib import admin

from .models import (
    PrimaryFocusAssignment,
    ScheduleProposal,
    SchedulingPreference,
    StrategicCommitment,
    WeeklyReview,
)


@admin.register(PrimaryFocusAssignment)
class PrimaryFocusAssignmentAdmin(admin.ModelAdmin):
    list_display = ("id", "workspace", "objective", "source", "started_at", "ended_at")
    list_filter = ("source",)
    search_fields = ("id", "objective__title", "workspace__owner__email")
    readonly_fields = (
        "id", "workspace", "objective", "source", "started_at", "ended_at", "created_at", "created_by"
    )

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(StrategicCommitment)
class StrategicCommitmentAdmin(admin.ModelAdmin):
    list_display = ("id", "workspace", "date", "task", "status", "source")
    list_filter = ("status", "source", "date")
    search_fields = ("id", "task__title", "workspace__owner__email")
    readonly_fields = tuple(field.name for field in StrategicCommitment._meta.fields)

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(WeeklyReview)
class WeeklyReviewAdmin(admin.ModelAdmin):
    list_display = ("week_start", "workspace", "status", "timezone_name", "reviewed_at")
    list_filter = ("status", "timezone_name")
    search_fields = ("workspace__owner__email",)
    readonly_fields = tuple(field.name for field in WeeklyReview._meta.fields)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(SchedulingPreference)
class SchedulingPreferenceAdmin(admin.ModelAdmin):
    list_display = ("workspace", "minimum_focus_minutes", "weekly_focus_days", "updated_at")
    readonly_fields = tuple(field.name for field in SchedulingPreference._meta.fields)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(ScheduleProposal)
class ScheduleProposalAdmin(admin.ModelAdmin):
    list_display = ("id", "workspace", "week_start", "status", "expires_at", "accepted_at")
    list_filter = ("status",)
    readonly_fields = tuple(field.name for field in ScheduleProposal._meta.fields)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
