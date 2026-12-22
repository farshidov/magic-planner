from django.contrib import admin

from .models import DecisionAttempt, DecisionSignal


class ReadOnlyAdmin(admin.ModelAdmin):
    def get_readonly_fields(self, request, obj=None):
        return [field.name for field in self.model._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(DecisionAttempt)
class DecisionAttemptAdmin(ReadOnlyAdmin):
    list_display = ("decision_key", "workspace", "attempt", "status", "created_at")
    list_filter = ("decision_key", "status")


@admin.register(DecisionSignal)
class DecisionSignalAdmin(ReadOnlyAdmin):
    list_display = ("decision_key", "workspace", "source", "status", "confidence", "updated_at")
    list_filter = ("decision_key", "source", "status")
