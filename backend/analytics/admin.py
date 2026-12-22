from django.contrib import admin

from .models import ProductEvent, WorkspaceFeatureFlag


@admin.register(ProductEvent)
class ProductEventAdmin(admin.ModelAdmin):
    list_display = ("event_name", "workspace", "occurred_at", "app_version")
    list_filter = ("event_name", "event_version")
    readonly_fields = tuple(field.name for field in ProductEvent._meta.fields)
    search_fields = ("workspace__owner__email", "event_key")

    def has_add_permission(self, request):
        return False


@admin.register(WorkspaceFeatureFlag)
class WorkspaceFeatureFlagAdmin(admin.ModelAdmin):
    list_display = ("key", "workspace", "enabled", "updated_at")
    list_filter = ("key", "enabled")
    search_fields = ("key", "workspace__owner__email")
    raw_id_fields = ("workspace",)
