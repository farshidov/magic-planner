"""Read-only aggregate health for the Web Push rollout."""

from __future__ import annotations

import json
from uuid import UUID

from django.core.management.base import BaseCommand, CommandError
from django.db.models import Count, Max

from analytics.models import ProductEvent, WorkspaceFeatureFlag
from graph.models import Workspace
from jobs.services import database_context

from ...config import vapid_configuration_ready
from ...models import DailyPushDelivery, ItemPushDelivery, ReleasePushDelivery, WebPushSubscription
from ...services import current_release_version


class Command(BaseCommand):
    help = "Report aggregate notification delivery health without endpoint, key, or content data."

    def add_arguments(self, parser):
        parser.add_argument("--workspace", type=UUID, required=False)

    def handle(self, *args, **options):
        with database_context(staff=True):
            workspaces = Workspace.objects.all()
            workspace_id = options.get("workspace")
            if workspace_id:
                workspaces = workspaces.filter(pk=workspace_id)
            if workspace_id and not workspaces.exists():
                raise CommandError("Workspace not found")
            workspace_ids = list(workspaces.values_list("pk", flat=True))
            flags = {}
            for row in WorkspaceFeatureFlag.objects.filter(
                    workspace_id__in=workspace_ids,
                    key__in=["web_push", "scheduled_item_push", "release_push"],
                ).values("workspace_id", "key", "enabled"):
                flags.setdefault(str(row["workspace_id"]), {})[row["key"]] = row["enabled"]
            daily = DailyPushDelivery.objects.filter(workspace_id__in=workspace_ids)
            item = ItemPushDelivery.objects.filter(workspace_id__in=workspace_ids)
            release = ReleasePushDelivery.objects.filter(workspace_id__in=workspace_ids)
            counts = {}
            for row in (
                list(daily.values("status").annotate(count=Count("id")))
                + list(item.values("status").annotate(count=Count("id")))
                + list(release.values("status").annotate(count=Count("id")))
            ):
                counts[row["status"]] = counts.get(row["status"], 0) + row["count"]
            click_events = ProductEvent.objects.filter(
                workspace_id__in=workspace_ids, event_name="push_opened"
            )
            click_count = click_events.count()
            release_click_count = click_events.filter(properties__delivery_kind="release_update").count()
            report = {
                "vapid_ready": vapid_configuration_ready(),
                "release_version": current_release_version() or None,
                "feature_flags": flags,
                "active_devices": WebPushSubscription.objects.filter(
                    user__workspace__id__in=workspace_ids, enabled=True
                ).count(),
                "deliveries": {key: counts.get(key, 0) for key in ("scheduled", "sent", "skipped", "failed", "unknown")},
                "last_planned_for": daily.aggregate(value=Max("planned_for"))["value"],
                "last_accepted_at": daily.filter(status=DailyPushDelivery.STATUS_SENT).aggregate(value=Max("sent_at"))["value"],
                "item_last_planned_for": item.aggregate(value=Max("planned_for"))["value"],
                "item_last_accepted_at": item.filter(status=ItemPushDelivery.STATUS_SENT).aggregate(value=Max("sent_at"))["value"],
                "release_deliveries": {key: counts.get(key, 0) for key in ("scheduled", "sent", "skipped", "failed", "unknown")},
                "release_last_planned_for": release.aggregate(value=Max("planned_for"))["value"],
                "release_last_accepted_at": release.filter(status=ReleasePushDelivery.STATUS_SENT).aggregate(value=Max("sent_at"))["value"],
                "click_count": click_count,
                "release_click_count": release_click_count,
            }
        self.stdout.write(json.dumps(report, ensure_ascii=False, default=str, sort_keys=True))
