"""Read-only, content-free evidence for one explicitly selected pilot workspace."""
import json
from uuid import UUID

from django.core.management.base import BaseCommand, CommandError
from django.db.models import Count
from django.utils.dateparse import parse_datetime
from django.utils import timezone

from analytics.models import ProductEvent
from graph.models import Draft, Workspace
from jobs.services import database_context
from push_notifications.models import ItemPushDelivery, WebPushSubscription


class Command(BaseCommand):
    help = "Export aggregate pilot evidence; timestamps must include a timezone."

    def add_arguments(self, parser):
        parser.add_argument("--workspace", required=True, type=UUID)
        parser.add_argument("--start", required=True)
        parser.add_argument("--end", required=True)

    def handle(self, *args, **options):
        try:
            start, end = (parse_datetime(options[key]) for key in ("start", "end"))
        except ValueError:
            raise CommandError("Invalid timestamp")
        if not start or not end or timezone.is_naive(start) or timezone.is_naive(end) or start >= end:
            raise CommandError("Require timezone-aware start < end")
        with database_context(staff=True):
            workspace = Workspace.objects.filter(pk=options["workspace"]).first()
        if workspace is None:
            raise CommandError("Workspace not found")
        with database_context(user_id=workspace.owner_id):
            drafts = Draft.objects.filter(workspace=workspace, created_at__gte=start, created_at__lt=end)
            captures = drafts.filter(kind=Draft.KIND_CAPTURE)
            applied = captures.filter(applied_at__isnull=False, applied_at__lt=end).count()
            total = captures.count()
            deliveries = ItemPushDelivery.objects.filter(workspace=workspace, created_at__gte=start, created_at__lt=end)
            events = ProductEvent.objects.filter(workspace=workspace, occurred_at__gte=start, occurred_at__lt=end)
            report = {
                "workspace": str(workspace.pk), "start": start.isoformat(), "end": end.isoformat(),
                "capture_drafts": total, "capture_applied": applied,
                "capture_apply_ratio": applied / total if total else None,
                "events": dict(events.values("event_name").annotate(n=Count("pk")).values_list("event_name", "n")),
                "item_deliveries": list(deliveries.values("status", "error_code").annotate(count=Count("pk")).order_by("status", "error_code")),
                "subscriptions_current": WebPushSubscription.objects.filter(user_id=workspace.owner_id, enabled=True).count(),
                "unmeasured": ["capture attempts before draft creation", "time to first task", "device receipt", "deep link success", "notification duplicates", "historical opt out"],
                "limitations": "Draft and delivery cohorts use creation time [start,end); statuses are current snapshots. Deleted/retained-out rows are absent. Sent means provider acceptance, not device receipt. Human observation must be supplied separately.",
            }
        self.stdout.write(json.dumps(report, ensure_ascii=False, sort_keys=True))
