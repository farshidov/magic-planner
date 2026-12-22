from __future__ import annotations

import logging
from datetime import timedelta

from celery import shared_task
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from .models import OutboxEvent, ProposalJob
from .services import database_context, process_attach_job as process_attach_job_service

logger = logging.getLogger(__name__)
OUTBOX_REPUBLISH_AFTER = timedelta(seconds=30)
OUTBOX_MAX_FAILURES = 12


@shared_task(name="jobs.tasks.publish_outbox")
def publish_outbox() -> int:
    """Publish due identifier-only outbox events; unfinished jobs are republished safely."""
    published = 0
    with database_context(staff=True):
        now = timezone.now()
        with transaction.atomic():
            due = list(
                OutboxEvent.objects.select_for_update(skip_locked=True)
                .filter(status=OutboxEvent.STATUS_PENDING, available_at__lte=now)
                .filter(Q(last_published_at__isnull=True) | Q(last_published_at__lte=now - OUTBOX_REPUBLISH_AFTER))
                .order_by("created_at")[:100]
            )
            event_ids = [event.pk for event in due]

        for event_id in event_ids:
            dispatch_args = None
            dispatch_kind = ""
            with transaction.atomic():
                event = OutboxEvent.objects.select_for_update().filter(
                    pk=event_id, status=OutboxEvent.STATUS_PENDING, available_at__lte=timezone.now()
                ).first()
                if event is None:
                    continue
                if event.last_published_at and event.last_published_at > timezone.now() - OUTBOX_REPUBLISH_AFTER:
                    continue
                payload = event.payload if isinstance(event.payload, dict) else {}
                if event.event_type == "calendar_sync_requested":
                    required = {"calendar_id", "workspace_id", "requested_by_id"}
                    if not required.issubset(payload) or str(payload.get("workspace_id")) != str(event.workspace_id):
                        event.status = OutboxEvent.STATUS_DEAD
                        event.last_error_code = "invalid_outbox_payload"
                        event.save(update_fields=["status", "last_error_code"])
                        continue
                    dispatch_kind = "calendar"
                    dispatch_args = [
                        str(payload["calendar_id"]),
                        str(payload["workspace_id"]),
                        int(payload["requested_by_id"]),
                        str(event.pk),
                    ]
                elif event.event_type in {
                    "calendar_mirror_requested",
                    "planner_calendar_create_requested",
                    "calendar_mirror_reconcile_requested",
                    "calendar_watch_renew_requested",
                }:
                    required = {"workspace_id", "requested_by_id"}
                    target_key = "focus_block_id" if event.event_type == "calendar_mirror_requested" else "planner_calendar_id"
                    if (
                        not required.issubset(payload)
                        or target_key not in payload
                        or str(payload.get("workspace_id")) != str(event.workspace_id)
                    ):
                        event.status = OutboxEvent.STATUS_DEAD
                        event.last_error_code = "invalid_outbox_payload"
                        event.save(update_fields=["status", "last_error_code"])
                        continue
                    from graph.models import Workspace

                    owner_id = Workspace.objects.filter(pk=event.workspace_id).values_list("owner_id", flat=True).first()
                    if not owner_id or int(payload["requested_by_id"]) != int(owner_id):
                        event.status = OutboxEvent.STATUS_DEAD
                        event.last_error_code = "invalid_outbox_tenant"
                        event.save(update_fields=["status", "last_error_code"])
                        continue
                    dispatch_kind = "calendar_mirror"
                    dispatch_args = [str(event.pk), str(event.workspace_id), int(payload["requested_by_id"])]
                elif event.event_type in {"proposal_requested", "hierarchy_proposal_requested"} and {
                    "job_id", "workspace_id", "requested_by_id"
                }.issubset(payload):
                    dispatch_kind = "proposal"
                else:
                    event.status = OutboxEvent.STATUS_DEAD
                    event.last_error_code = "invalid_outbox_payload"
                    event.save(update_fields=["status", "last_error_code"])
                    continue

                if dispatch_kind == "proposal":
                    job = ProposalJob.objects.filter(pk=event.aggregate_id, workspace_id=event.workspace_id).first()
                    if job is None or job.status in {
                        ProposalJob.STATUS_SUCCEEDED,
                        ProposalJob.STATUS_FAILED,
                        ProposalJob.STATUS_DEAD,
                    }:
                        event.status = OutboxEvent.STATUS_CONSUMED
                        event.consumed_at = timezone.now()
                        event.save(update_fields=["status", "consumed_at"])
                        continue
                    if job.available_at > timezone.now():
                        event.available_at = job.available_at
                        event.save(update_fields=["available_at"])
                        continue
                    dispatch_args = [
                        payload["job_id"], payload["workspace_id"], int(payload["requested_by_id"])
                    ]
                event.last_published_at = timezone.now()
                event.available_at = timezone.now() + OUTBOX_REPUBLISH_AFTER
                event.save(update_fields=["last_published_at", "available_at"])

            if dispatch_args is not None:
                try:
                    if dispatch_kind == "calendar":
                        from calendar_sync.tasks import sync_selected_calendar

                        sync_selected_calendar.apply_async(args=dispatch_args, task_id=str(event_id))
                    elif dispatch_kind == "calendar_mirror":
                        from calendar_sync.tasks import process_calendar_mirror_outbox

                        process_calendar_mirror_outbox.apply_async(args=dispatch_args, task_id=str(event_id))
                    else:
                        process_attach_job_task.apply_async(args=dispatch_args, task_id=dispatch_args[0])
                except Exception as exc:
                    with transaction.atomic():
                        pending = OutboxEvent.objects.select_for_update().filter(
                            pk=event_id, status=OutboxEvent.STATUS_PENDING
                        )
                        if dispatch_kind == "calendar_mirror":
                            pending = pending.filter(payload=payload)
                        event = pending.first()
                        if event is None:
                            continue
                        event.attempt_count += 1
                        event.last_error_code = "broker_publish_failed"
                        if dispatch_kind in {"calendar", "calendar_mirror"}:
                            if event.attempt_count >= OUTBOX_MAX_FAILURES:
                                event.status = OutboxEvent.STATUS_DEAD
                                event.available_at = timezone.now()
                            else:
                                event.available_at = timezone.now() + timedelta(
                                    seconds=min(300, 2 ** event.attempt_count * 5)
                                )
                            event.last_published_at = None
                            event.save(update_fields=[
                                "attempt_count", "last_error_code", "status", "available_at", "last_published_at",
                            ])
                            logger.warning(
                                "outbox_publish_failed",
                                extra={"event_id": str(event.pk), "exception_type": type(exc).__name__},
                            )
                            continue
                        job = ProposalJob.objects.select_for_update().filter(
                            pk=event.aggregate_id, workspace_id=event.workspace_id
                        ).first()
                        if job is None or job.status in {
                            ProposalJob.STATUS_SUCCEEDED,
                            ProposalJob.STATUS_FAILED,
                            ProposalJob.STATUS_DEAD,
                        }:
                            event.status = OutboxEvent.STATUS_CONSUMED
                            event.consumed_at = timezone.now()
                            event.save(update_fields=["status", "consumed_at"])
                            continue
                        if event.attempt_count >= OUTBOX_MAX_FAILURES:
                            event.status = OutboxEvent.STATUS_DEAD
                            event.available_at = timezone.now()
                            job.status = ProposalJob.STATUS_DEAD
                            job.error_code = "broker_unavailable"
                            job.completed_at = timezone.now()
                            job.save(update_fields=["status", "error_code", "completed_at", "updated_at"])
                        else:
                            event.available_at = timezone.now() + timedelta(
                                seconds=min(300, 2 ** event.attempt_count * 5)
                            )
                        event.save(
                            update_fields=["attempt_count", "last_error_code", "status", "available_at"]
                        )
                        logger.warning(
                            "outbox_publish_failed",
                            extra={"event_id": str(event.pk), "exception_type": type(exc).__name__},
                        )
                    continue
                published += 1
    return published


@shared_task(
    bind=True,
    name="jobs.tasks.process_attach_job",
    acks_late=True,
    reject_on_worker_lost=True,
    ignore_result=True,
)
def process_attach_job_task(self, job_id: str, workspace_id: str, requested_by_id: int) -> str:
    from django.contrib.auth import get_user_model
    from graph.dates import user_timezone

    # Workers run in settings.TIME_ZONE; dates the job writes (e.g. «today») follow the requester's zone.
    user = get_user_model().objects.filter(pk=requested_by_id).select_related("profile").first()
    if user is None:
        return process_attach_job_service(job_id, workspace_id, requested_by_id)
    with user_timezone(user):
        return process_attach_job_service(job_id, workspace_id, requested_by_id)


@shared_task(bind=True, name="jobs.tasks.release_heartbeat", ignore_result=True)
def release_heartbeat(self, beat_release):
    """Only acknowledge matching scheduler and worker builds, with a short-lived receipt."""
    from django.conf import settings
    from django.core.cache import cache
    if beat_release and beat_release == settings.WORKGRAPH_RELEASE_VERSION:
        cache.set(f"release:heartbeat:{beat_release}:{self.request.hostname}", timezone.now().timestamp(), 60)
