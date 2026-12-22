from django.contrib import admin
from django.db.models import Count

from .models import Draft, Memory, PackInstall, Preference, TranscriptSnippet, WorkItem, Workspace


@admin.register(Workspace)
class WorkspaceAdmin(admin.ModelAdmin):
    list_display = ("id", "owner", "name", "item_count", "updated_at")
    search_fields = ("owner__email", "name")

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(_items=Count("items"))

    @admin.display(description="کارت‌ها")
    def item_count(self, obj):
        return obj._items


@admin.register(WorkItem)
class WorkItemAdmin(admin.ModelAdmin):
    list_display = ("title", "workspace", "okr_level", "status", "priority", "due_on")
    list_filter = ("status", "okr_level", "priority")
    search_fields = ("title", "workspace__owner__email")
    raw_id_fields = ("workspace", "parent")


admin.site.register(PackInstall)
admin.site.register(Draft)
admin.site.register(TranscriptSnippet)
admin.site.register(Preference)
admin.site.register(Memory)
