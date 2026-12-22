from django.contrib import admin
from django.db.models import Sum

from .models import AiUsageDay, AiUsageEvent, BillingProviderEvent, Plan, Subscription, UsageDay


@admin.register(Plan)
class PlanAdmin(admin.ModelAdmin):
    list_display = ("slug", "name", "monthly_request_limit", "monthly_ai_limit", "commercially_eligible", "is_active")
    list_editable = ("is_active",)
    readonly_fields = ("entitlements",)


@admin.register(Subscription)
class SubscriptionAdmin(admin.ModelAdmin):
    list_display = ("user", "plan", "status", "started_at")
    list_filter = ("plan", "status")
    search_fields = ("user__email",)
    raw_id_fields = ("user",)


@admin.register(UsageDay)
class UsageDayAdmin(admin.ModelAdmin):
    list_display = ("user", "day", "request_count", "ai_count")
    list_filter = ("day",)
    search_fields = ("user__email",)
    date_hierarchy = "day"


@admin.register(AiUsageEvent)
class AiUsageEventAdmin(admin.ModelAdmin):
    list_display = (
        "created_at", "user", "provider", "service", "model", "status",
        "input_tokens", "output_tokens", "duration_seconds", "cost_microusd",
    )
    list_filter = ("provider", "service", "model", "status", "usage_source")
    search_fields = ("user__email", "request_id", "decision_key", "correlation_id")
    date_hierarchy = "created_at"
    readonly_fields = [field.name for field in AiUsageEvent._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(AiUsageDay)
class AiUsageDayAdmin(admin.ModelAdmin):
    list_display = (
        "day", "user", "provider", "service", "model", "request_count",
        "input_tokens", "output_tokens", "duration_seconds", "cost_microusd",
    )
    list_filter = ("provider", "service", "model", "day")
    search_fields = ("user__email",)
    date_hierarchy = "day"
    readonly_fields = [field.name for field in AiUsageDay._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(BillingProviderEvent)
class BillingProviderEventAdmin(admin.ModelAdmin):
    list_display = ("provider", "event_id", "event_type", "user", "status", "processed_at")
    list_filter = ("provider", "event_type", "status")
    search_fields = ("event_id", "object_id", "user__email")
    readonly_fields = (
        "provider", "event_id", "event_type", "event_created_at", "object_id", "user",
        "status", "safe_snapshot", "processed_at",
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
