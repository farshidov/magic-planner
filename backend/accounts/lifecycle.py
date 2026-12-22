from __future__ import annotations

from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.db.models.deletion import ProtectedError
from django.utils import timezone

from billing.models import BillingProviderEvent, Subscription
from calendar_sync.models import CalendarConnection
from execution.models import Decomposition, DecompositionResult, ExecutionRecord, FocusBlock
from graph.models import WorkItem, Workspace
from jobs.models import OutboxEvent, ProposalJob
from planning.models import (
    ExperimentAction,
    PrimaryFocusAssignment,
    StrategyExperiment,
    StrategyExperimentEvaluation,
    StrategicCommitment,
)
from push_notifications.models import DailyPushDelivery, ItemPushDelivery, ReleasePushDelivery
from semantic_judgments.models import SemanticJudgment

from .models import AccountDeletionRequest, EmailChallenge, Profile

User = get_user_model()


def _active_request(user_id):
    return AccountDeletionRequest.objects.filter(
        user_id=user_id,
        status__in=[
            AccountDeletionRequest.STATUS_SCHEDULED,
            AccountDeletionRequest.STATUS_BLOCKED,
            AccountDeletionRequest.STATUS_PROCESSING,
        ],
    ).order_by("-requested_at").first()


def request_account_deletion(*, user, password: str, confirmation: str) -> tuple[AccountDeletionRequest | None, str | None]:
    if not getattr(settings, "ACCOUNT_DELETION_EXECUTION_ENABLED", False):
        return None, "deletion_not_enabled"
    if confirmation != "حذف حساب":
        return None, "confirmation_mismatch"
    if not user.has_usable_password():
        return None, "password_reauthentication_required"
    if not user.check_password(password or ""):
        return None, "reauthentication_failed"

    with transaction.atomic():
        existing = AccountDeletionRequest.objects.select_for_update().filter(
            user_id=user.pk,
            status__in=[
                AccountDeletionRequest.STATUS_SCHEDULED,
                AccountDeletionRequest.STATUS_BLOCKED,
                AccountDeletionRequest.STATUS_PROCESSING,
            ],
        ).order_by("-requested_at").first()
        if existing:
            return existing, None
        workspace_id = Workspace.objects.filter(owner_id=user.pk).values_list("pk", flat=True).first()
        grace_days = getattr(settings, "ACCOUNT_DELETION_GRACE_DAYS", 7)
        row = AccountDeletionRequest.objects.create(
            user=user,
            workspace_id_snapshot=workspace_id,
            status=AccountDeletionRequest.STATUS_SCHEDULED,
            requested_at=timezone.now(),
            scheduled_for=timezone.now() + timedelta(days=grace_days),
        )
    return row, None


def cancel_account_deletion(*, user) -> tuple[AccountDeletionRequest | None, str | None]:
    with transaction.atomic():
        row = AccountDeletionRequest.objects.select_for_update().filter(
            user_id=user.pk,
        ).order_by("-requested_at").first()
        if not row:
            return None, "request_not_found"
        if row.status == AccountDeletionRequest.STATUS_CANCELLED:
            return row, None
        if row.status not in {AccountDeletionRequest.STATUS_SCHEDULED, AccountDeletionRequest.STATUS_BLOCKED}:
            return None, "deletion_already_processing"
        row.status = AccountDeletionRequest.STATUS_CANCELLED
        row.cancelled_at = timezone.now()
        row.blocker_code = ""
        row.save(update_fields=["status", "cancelled_at", "blocker_code", "updated_at"])
        return row, None


def _deletion_blocker(user, workspace_id) -> str:
    if workspace_id and CalendarConnection.objects.filter(workspace_id=workspace_id).exists():
        # The user must use the normal disconnect flow, which revokes and erases
        # local OAuth credentials. Planner never removes externally-owned events.
        return "calendar_connection_active"
    subscription = Subscription.objects.filter(user_id=user.pk).first()
    if subscription and (
        subscription.provider != Subscription.PROVIDER_NONE
        or subscription.provider_customer_id
        or subscription.provider_subscription_id
        or subscription.stripe_customer_id
    ):
        # Payment history remains attached until a separately verified retention
        # process releases it; user deletion must not erase a legal/audit ledger.
        return "billing_retention_review"
    if BillingProviderEvent.objects.filter(user_id=user.pk).exists():
        return "billing_retention_review"
    if workspace_id and ProposalJob.objects.filter(
        workspace_id=workspace_id, status=ProposalJob.STATUS_RUNNING
    ).exists():
        return "proposal_worker_active"
    if workspace_id and OutboxEvent.objects.filter(
        workspace_id=workspace_id,
        status=OutboxEvent.STATUS_PENDING,
        last_published_at__isnull=False,
        event_type__in=[
            "calendar_sync_requested", "calendar_mirror_requested", "planner_calendar_create_requested",
            "calendar_mirror_reconcile_requested", "calendar_watch_renew_requested",
        ],
    ).exists():
        return "calendar_worker_active"
    if workspace_id and SemanticJudgment.objects.filter(
        workspace_id=workspace_id, status=SemanticJudgment.STATUS_RUNNING
    ).exists():
        return "semantic_worker_active"
    if workspace_id and (DailyPushDelivery.objects.filter(
        workspace_id=workspace_id, status=DailyPushDelivery.STATUS_SENDING
    ).exists() or ItemPushDelivery.objects.filter(
        workspace_id=workspace_id, status=ItemPushDelivery.STATUS_SENDING
    ).exists() or ReleasePushDelivery.objects.filter(
        workspace_id=workspace_id, status=ReleasePushDelivery.STATUS_SENDING
    ).exists()):
        return "push_worker_active"
    return ""


def _delete_protected_workspace_history(workspace_id) -> None:
    """Delete protected references only inside a confirmed whole-account purge."""
    StrategyExperimentEvaluation.objects.filter(workspace_id=workspace_id).delete()
    ExperimentAction.objects.filter(workspace_id=workspace_id).delete()
    StrategyExperiment.objects.filter(workspace_id=workspace_id).delete()

    from onboarding.models import OnboardingSession
    from calendar_sync.models import FocusBlockCalendarLink

    OnboardingSession.objects.filter(workspace_id=workspace_id).delete()
    DecompositionResult.objects.filter(decomposition__workspace_id=workspace_id).delete()
    Decomposition.objects.filter(workspace_id=workspace_id).delete()

    # Corrections and undo rows form a protected append-only chain. They are
    # erased together here, after explicit account deletion confirmation.
    ExecutionRecord.objects.filter(workspace_id=workspace_id).update(corrects=None, reverses=None)
    ExecutionRecord.objects.filter(workspace_id=workspace_id).delete()
    FocusBlockCalendarLink.objects.filter(workspace_id=workspace_id).delete()
    FocusBlock.objects.filter(workspace_id=workspace_id).delete()

    # Reschedule links are protected in both directions. Clear them only during
    # this all-or-nothing account purge before removing the complete ledger.
    StrategicCommitment.objects.filter(workspace_id=workspace_id).update(
        rescheduled_from=None, rescheduled_to=None
    )
    StrategicCommitment.objects.filter(workspace_id=workspace_id).delete()
    PrimaryFocusAssignment.objects.filter(workspace_id=workspace_id).delete()

    # Hierarchy-item deletion stays PROTECT in normal product flows. This
    # dedicated user-wide path removes every external reference first, then
    # unlinks the complete tree inside the same transaction.
    # all_objects: trashed rows still hold PROTECT parent links and must go too.
    WorkItem.all_objects.filter(workspace_id=workspace_id).update(parent=None)
    WorkItem.all_objects.filter(workspace_id=workspace_id).delete()
    ReleasePushDelivery.objects.filter(workspace_id=workspace_id).delete()
    DailyPushDelivery.objects.filter(workspace_id=workspace_id).delete()
    ItemPushDelivery.objects.filter(workspace_id=workspace_id).delete()


def _mark_workers_stopped(workspace_id) -> None:
    if not workspace_id:
        return
    now = timezone.now()
    ProposalJob.objects.filter(
        workspace_id=workspace_id,
        status__in=[ProposalJob.STATUS_QUEUED, ProposalJob.STATUS_RETRY_WAIT],
    ).update(
        status=ProposalJob.STATUS_DEAD,
        completed_at=now,
        error_code="account_deletion",
        updated_at=now,
    )
    OutboxEvent.objects.filter(
        workspace_id=workspace_id, status=OutboxEvent.STATUS_PENDING
    ).update(
        status=OutboxEvent.STATUS_DEAD,
        last_error_code="account_deletion",
    )
    SemanticJudgment.objects.filter(
        workspace_id=workspace_id, status=SemanticJudgment.STATUS_PENDING
    ).update(
        status=SemanticJudgment.STATUS_STALE,
        error_code="account_deletion",
        completed_at=now,
    )


def _process_one(request_id) -> str:
    from jobs.services import database_context

    blocker = ""
    try:
        with database_context(staff=True):
            with transaction.atomic():
                row = AccountDeletionRequest.objects.select_for_update().filter(
                    pk=request_id,
                    status__in=[
                        AccountDeletionRequest.STATUS_SCHEDULED,
                        AccountDeletionRequest.STATUS_BLOCKED,
                        AccountDeletionRequest.STATUS_PROCESSING,
                    ],
                    scheduled_for__lte=timezone.now(),
                    user__isnull=False,
                ).first()
                if not row:
                    return "skipped"
                user = User.objects.select_for_update().filter(pk=row.user_id).first()
                if not user:
                    AccountDeletionRequest.objects.filter(pk=row.pk).update(
                        status=AccountDeletionRequest.STATUS_COMPLETED,
                        blocker_code="",
                        completed_at=timezone.now(),
                        workspace_id_snapshot=None,
                    )
                    return "completed"
                workspace_id = row.workspace_id_snapshot
                blocker = _deletion_blocker(user, workspace_id)
                if blocker:
                    row.blocker_code = blocker
                    if row.status == AccountDeletionRequest.STATUS_PROCESSING:
                        row.save(update_fields=["blocker_code", "updated_at"])
                        return "processing"
                    row.status = AccountDeletionRequest.STATUS_BLOCKED
                    row.save(update_fields=["status", "blocker_code", "updated_at"])
                    return "blocked"

                if row.status != AccountDeletionRequest.STATUS_PROCESSING:
                    row.status = AccountDeletionRequest.STATUS_PROCESSING
                    row.processing_started_at = timezone.now()
                    row.blocker_code = ""
                    row.save(update_fields=["status", "processing_started_at", "blocker_code", "updated_at"])
                    _mark_workers_stopped(workspace_id)
                    Profile.objects.filter(user_id=user.pk).update(
                        daily_push_enabled=False,
                        morning_digest_enabled=False,
                        night_summary_enabled=False,
                    )
                    user.is_active = False
                    user.save(update_fields=["is_active"])
                    from accounts.services import revoke_all_sessions

                    revoke_all_sessions(user)
                    return "processing"

                drain_hours = max(1, min(24, int(getattr(settings, "ACCOUNT_DELETION_DRAIN_HOURS", 1))))
                if row.processing_started_at and row.processing_started_at > timezone.now() - timedelta(hours=drain_hours):
                    return "processing"
                if user.email:
                    EmailChallenge.objects.filter(identifier__iexact=user.email).delete()
                profile = Profile.objects.filter(user_id=user.pk).first()
                if profile and profile.phone:
                    EmailChallenge.objects.filter(identifier=profile.phone).delete()
                if user.username.startswith("phone:"):
                    EmailChallenge.objects.filter(identifier=user.username.removeprefix("phone:")).delete()
                _delete_protected_workspace_history(workspace_id)
                try:
                    user.delete()
                except (ProtectedError, IntegrityError):
                    raise
                AccountDeletionRequest.objects.filter(pk=request_id).update(
                    user=None,
                    workspace_id_snapshot=None,
                    status=AccountDeletionRequest.STATUS_COMPLETED,
                    blocker_code="",
                    completed_at=timezone.now(),
                )
        return "completed"
    except ProtectedError:
        blocker = "protected_domain_reference"
    except IntegrityError:
        blocker = "database_reference_conflict"

    with database_context(staff=True):
        AccountDeletionRequest.objects.filter(
            pk=request_id,
            status__in=[
                AccountDeletionRequest.STATUS_SCHEDULED,
                AccountDeletionRequest.STATUS_BLOCKED,
                AccountDeletionRequest.STATUS_PROCESSING,
            ],
            scheduled_for__lte=timezone.now(),
        ).update(status=AccountDeletionRequest.STATUS_BLOCKED, blocker_code=blocker)
    return "blocked"


def process_due_account_deletions(limit: int = 50) -> dict[str, int | bool]:
    if not getattr(settings, "ACCOUNT_DELETION_EXECUTION_ENABLED", False):
        return {"enabled": False, "completed": 0, "blocked": 0}
    from jobs.services import database_context

    now = timezone.now()
    with database_context(staff=True):
        request_ids = list(
            AccountDeletionRequest.objects.filter(
                status__in=[
                    AccountDeletionRequest.STATUS_SCHEDULED,
                    AccountDeletionRequest.STATUS_BLOCKED,
                    AccountDeletionRequest.STATUS_PROCESSING,
                ],
                scheduled_for__lte=now,
                user__isnull=False,
            ).order_by("scheduled_for", "requested_at").values_list("pk", flat=True)[:limit]
        )
    completed = blocked = 0
    for request_id in request_ids:
        state = _process_one(request_id)
        completed += state == "completed"
        blocked += state == "blocked"
    return {"enabled": True, "completed": completed, "blocked": blocked}
