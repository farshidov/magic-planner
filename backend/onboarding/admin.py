from django.contrib import admin

from .models import OnboardingSession


@admin.register(OnboardingSession)
class OnboardingSessionAdmin(admin.ModelAdmin):
    list_display = ("id", "workspace", "status", "step", "started_at", "completed_at")
    list_filter = ("status", "step", "started_at")
    search_fields = ("workspace__owner__email", "focus_objective__title")
    readonly_fields = tuple(field.name for field in OnboardingSession._meta.fields)
    raw_id_fields = ("workspace", "focus_objective", "proposal_draft")
