"""End routines left running under initiatives that were completed before 0.12.

Dry run by default: prints counts only (no titles, tokens or endpoints). ``--apply``
changes rows through the same service the app uses (graph.lifecycle.stop_routines),
inside one transaction per workspace, under the owner's RLS scope and time zone.
Running it twice changes nothing the second time.

    python manage.py repair_closed_routines                # dry run, every workspace
    python manage.py repair_closed_routines --workspace <uuid> --apply
"""

from django.core.management.base import BaseCommand
from django.db import transaction
from django.db.models import Q

from graph.lifecycle import ACTIVE, RECURRING, closed_ancestor, stop_routines
from graph.models import WorkItem, Workspace


def _routines_under(initiative_ids):
    return WorkItem.objects.filter(parent_id__in=initiative_ids, status__in=ACTIVE, recurrence__in=RECURRING).filter(
        Q(okr_level=WorkItem.OKR_TASK) | Q(okr_level__isnull=True))


class Command(BaseCommand):
    help = "Stop recurring tasks still active under completed initiatives (dry run unless --apply)."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true", help="Write the changes (default: dry run).")
        parser.add_argument("--workspace", help="Only this workspace id.")

    def handle(self, *args, **options):
        from jobs.services import database_context

        apply = options["apply"]
        with database_context(staff=True):
            workspaces = Workspace.objects.all()
            if options.get("workspace"):
                workspaces = workspaces.filter(pk=options["workspace"])
            targets = list(workspaces.values_list("pk", "owner_id"))
        totals = {"workspaces": 0, "initiatives": 0, "routines_stopped": 0, "deliveries_skipped": 0}
        for workspace_id, owner_id in targets:
            with database_context(user_id=owner_id):
                counts = self._one(workspace_id, owner_id, apply)
            if any(counts.values()):
                totals["workspaces"] += 1
                for key, value in counts.items():
                    totals[key] += value
                self.stdout.write(f"workspace {workspace_id}: {counts}")
        mode = "APPLIED" if apply else "DRY RUN (nothing changed; add --apply)"
        self.stdout.write(f"{mode}: {totals}")

    def _one(self, workspace_id, owner_id, apply):
        from django.contrib.auth import get_user_model

        from graph.dates import user_timezone
        from push_notifications.models import ItemPushDelivery

        owner = get_user_model().objects.get(pk=owner_id)
        counts = {"initiatives": 0, "routines_stopped": 0, "deliveries_skipped": 0}
        with user_timezone(owner), transaction.atomic():
            workspace = Workspace.objects.select_for_update().get(pk=workspace_id)
            done = list(WorkItem.objects.select_for_update().filter(
                workspace=workspace, okr_level=WorkItem.OKR_INITIATIVE, status=WorkItem.STATUS_DONE,
            ).order_by("pk"))
            pending = _routines_under([row.pk for row in done]).filter(workspace=workspace)
            per_parent = {}
            for parent_id in pending.values_list("parent_id", flat=True):
                per_parent[parent_id] = per_parent.get(parent_id, 0) + 1
            counts["initiatives"] = len(per_parent)
            # Snapshot before stop_routines settles its own deliveries, so the preview
            # and the apply receipt include the same reminders.
            # Deliveries still queued for work that is ended or paused (the guard would skip
            # them at send time; this settles them now so nothing is left "scheduled").
            queued = ItemPushDelivery.objects.select_related("work_item__parent__parent__parent").filter(
                workspace=workspace, status=ItemPushDelivery.STATUS_SCHEDULED)
            stale = [
                row.pk for row in queued
                if row.work_item.recurrence_stop_reason
                or (row.work_item.status in ACTIVE and row.work_item.parent_id and closed_ancestor(row.work_item))
            ]
            if apply:
                for initiative in done:
                    if initiative.pk in per_parent:
                        counts["routines_stopped"] += len(stop_routines(initiative))
            else:
                counts["routines_stopped"] = sum(per_parent.values())
            counts["deliveries_skipped"] = len(stale)
            if apply and stale:
                ItemPushDelivery.objects.filter(pk__in=stale, status=ItemPushDelivery.STATUS_SCHEDULED).update(
                    status=ItemPushDelivery.STATUS_SKIPPED, error_code="ancestor_closed")
        return counts
