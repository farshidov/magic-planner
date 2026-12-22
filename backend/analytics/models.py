import uuid

from django.conf import settings
from django.core.serializers.json import DjangoJSONEncoder
from django.db import models
from django.db.models import Q

from graph.models import Workspace


class ProductEvent(models.Model):
    """Server-owned behavioral facts; properties are bounded and non-content."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="product_events"
    )
    workspace = models.ForeignKey(
        Workspace, on_delete=models.CASCADE, related_name="product_events"
    )
    event_name = models.CharField(max_length=64)
    event_version = models.PositiveSmallIntegerField(default=1)
    event_key = models.CharField(max_length=128, blank=True, default="")
    occurred_at = models.DateTimeField()
    session_id = models.CharField(max_length=64, blank=True, default="")
    app_version = models.CharField(max_length=24, blank=True, default="")
    entity_type = models.CharField(max_length=32, blank=True, default="")
    entity_id = models.UUIDField(null=True, blank=True)
    properties = models.JSONField(default=dict, encoder=DjangoJSONEncoder)

    class Meta:
        indexes = [
            models.Index(fields=["workspace", "occurred_at"], name="analytics_evt_ws_time_idx"),
            models.Index(fields=["event_name", "occurred_at"], name="analytics_evt_name_time_idx"),
            models.Index(fields=["occurred_at"], name="analytics_evt_time_idx"),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["workspace", "event_key"],
                condition=~Q(event_key=""),
                name="analytics_evt_ws_key_uniq",
            )
        ]


class WorkspaceFeatureFlag(models.Model):
    """Explicit workspace overrides; absent records resolve to default-off."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    workspace = models.ForeignKey(
        Workspace, on_delete=models.CASCADE, related_name="feature_flags"
    )
    key = models.CharField(max_length=64)
    enabled = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [models.Index(fields=["workspace", "key"], name="analytics_flag_ws_key_idx")]
        constraints = [
            models.UniqueConstraint(
                fields=["workspace", "key"], name="analytics_flag_ws_key_uniq"
            )
        ]
