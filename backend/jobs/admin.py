from django.contrib import admin

from .models import OutboxEvent, ProposalJob


@admin.register(ProposalJob)
class ProposalJobAdmin(admin.ModelAdmin):
    list_display = ("id", "workspace", "status", "attempts", "max_attempts", "correlation_id", "error_code", "created_at")
    list_filter = ("status", "kind", "created_at")
    search_fields = ("id", "correlation_id", "workspace__owner__email")
    readonly_fields = tuple(field.name for field in ProposalJob._meta.fields)
    raw_id_fields = ("workspace", "requested_by", "result_draft")


@admin.register(OutboxEvent)
class OutboxEventAdmin(admin.ModelAdmin):
    list_display = ("id", "event_type", "status", "attempt_count", "last_error_code", "created_at")
    list_filter = ("status", "event_type", "created_at")
    search_fields = ("id", "aggregate_id", "workspace__owner__email")
    readonly_fields = tuple(field.name for field in OutboxEvent._meta.fields)
    raw_id_fields = ("workspace",)


