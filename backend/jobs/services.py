from __future__ import annotations

import logging
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import timedelta

from django.conf import settings
from django.db import connection, transaction
from django.db.models import F, Sum
from django.utils import timezone

from accounts.services import ensure_subscription
from billing.models import UsageDay
from billing.ai_usage import record_usage_event
from graph.attach import AttachError, propose_attach, sanitize_ops
from graph.idempotency import IDEMPOTENCY_CONFLICT, remember_response, replay_or_lock
from graph.models import Draft, WorkItem, Workspace
from rest_framework.response import Response

from .models import OutboxEvent, ProposalJob

logger = logging.getLogger(__name__)
PROMPT_VERSION = "attach-v1"
WORKER_LEASE = timedelta(minutes=3)
RETRY_DELAYS = (15, 60)
_claim = ContextVar("proposal_job_claim", default=None)


class LostJobClaim(Exception):
    pass


def assert_current_claim(job_id):
    """Call inside the mutation transaction before applying provider results."""
    job = ProposalJob.objects.select_for_update().get(pk=job_id)
    if (job.status != ProposalJob.STATUS_RUNNING or job.claim_token != _claim.get()
            or not job.lease_expires_at or job.lease_expires_at <= timezone.now()):
        raise LostJobClaim()
    return job


def _dispatch_guard(job_id, user_id, claim_token):
    now = timezone.now()
    with transaction.atomic():
        job = ProposalJob.objects.select_for_update().filter(pk=job_id, requested_by_id=user_id).first()
        if (job is None or job.status != ProposalJob.STATUS_RUNNING or job.claim_token != claim_token
                or not job.lease_expires_at or job.lease_expires_at <= now):
            raise LostJobClaim()
        job.provider_dispatched_at = job.provider_dispatched_at or now
        job.lease_expires_at = now + WORKER_LEASE
        job.save(update_fields=["provider_dispatched_at", "lease_expires_at", "updated_at"])


def create_goal_suggestion_job(*, workspace, user, task, source="capture"):
    """Queue one bounded suggestion attempt for an orphan task."""
    from graph.idempotency import request_fingerprint

    key = f"task:{task.pk}:revision:{task.updated_at.isoformat()}"
    request_data = {"child_id": str(task.pk), "source": str(source)[:24]}
    fingerprint = request_fingerprint(request_data)
    with transaction.atomic():
        existing = ProposalJob.objects.filter(
            workspace=workspace, kind=ProposalJob.KIND_GOAL_SUGGESTION,
            idempotency_key=key,
        ).first()
        if existing:
            return {"status": "pending" if existing.status in {ProposalJob.STATUS_QUEUED, ProposalJob.STATUS_RUNNING, ProposalJob.STATUS_RETRY_WAIT} else "none", "job_id": str(existing.pk)}
        now = timezone.now()
        job = ProposalJob.objects.create(
            workspace=workspace, requested_by=user, kind=ProposalJob.KIND_GOAL_SUGGESTION,
            child_id=task.pk, idempotency_key=key, request_hash=fingerprint,
            source_revisions={str(task.pk): task.updated_at.isoformat()},
            input_data={"source": str(source)[:24]}, available_at=now,
            prompt_version="goal-suggestion-v1",
        )
        OutboxEvent.objects.create(
            workspace=workspace, event_type="proposal_requested", aggregate_id=job.pk,
            payload={"job_id": str(job.pk), "workspace_id": str(workspace.pk), "requested_by_id": user.pk},
            available_at=now,
        )
    return {"status": "pending", "job_id": str(job.pk), "poll_after_ms": 1200}


@contextmanager
def database_context(*, user_id: int | None = None, staff: bool = False):
    """Bind and always restore the connection-scoped RLS context for non-HTTP work."""
    previous_user = previous_staff = None
    if connection.vendor == "postgresql":
        with connection.cursor() as cursor:
            cursor.execute("SELECT current_setting('app.user_id', true), current_setting('app.is_staff', true)")
            previous_user, previous_staff = cursor.fetchone()
            cursor.execute("SELECT set_config('app.user_id', %s, false)", [str(user_id or "")])
            cursor.execute("SELECT set_config('app.is_staff', %s, false)", ["1" if staff else "0"])
    try:
        yield
    finally:
        if connection.vendor == "postgresql":
            with connection.cursor() as cursor:
                cursor.execute("SELECT set_config('app.user_id', %s, false)", [previous_user or ""])
                cursor.execute("SELECT set_config('app.is_staff', %s, false)", [previous_staff or "0"])


def _revision_snapshot(workspace: Workspace) -> dict[str, str]:
    return {
        str(row["id"]): row["updated_at"].isoformat()
        for row in workspace.items.values("id", "updated_at")
    }


def _source_is_current(workspace: Workspace, snapshot: dict[str, str]) -> bool:
    if not isinstance(snapshot, dict) or not snapshot:
        return False
    current = _revision_snapshot(workspace)
    return current == snapshot


def _revision_snapshot_for_apply(workspace: Workspace) -> dict[str, str]:
    return {
        str(row["id"]): row["updated_at"].isoformat()
        for row in workspace.items.select_for_update().values("id", "updated_at")
    }


def create_attach_job(*, workspace, user, child, parent, previous_draft, idempotency_key):
    request_data = {
        "child_id": str(child.pk),
        "parent_id": str(parent.pk),
        "previous_draft_id": str(previous_draft.pk) if previous_draft else None,
    }
    with transaction.atomic():
        fingerprint, replay = replay_or_lock(
            workspace, "hierarchy.propose_attach", idempotency_key, request_data
        )
        if replay:
            if replay.status_code != 202:
                return replay
            job_id = (replay.data or {}).get("job_id")
            if job_id and ProposalJob.objects.filter(
                pk=job_id, workspace=workspace, requested_by=user
            ).exists():
                return replay
            return Response(IDEMPOTENCY_CONFLICT, status=409)

        existing = ProposalJob.objects.filter(
            workspace=workspace, kind=ProposalJob.KIND_ATTACH, idempotency_key=idempotency_key
        ).first()
        if existing:
            if existing.request_hash != fingerprint:
                return Response(IDEMPOTENCY_CONFLICT, status=409)
            response = Response(
                {"job_id": str(existing.pk), "status": existing.status, "correlation_id": str(existing.correlation_id)},
                status=202,
            )
            return remember_response(
                workspace, "hierarchy.propose_attach", idempotency_key, fingerprint, response
            )

        now = timezone.now()
        job = ProposalJob.objects.create(
            workspace=workspace,
            requested_by=user,
            kind=ProposalJob.KIND_ATTACH,
            child_id=child.pk,
            parent_id=parent.pk,
            previous_draft_id=previous_draft.pk if previous_draft else None,
            idempotency_key=idempotency_key,
            request_hash=fingerprint,
            source_revisions=_revision_snapshot(workspace),
            available_at=now,
            prompt_version=PROMPT_VERSION,
        )
        OutboxEvent.objects.create(
            workspace=workspace,
            event_type="proposal_requested",
            aggregate_id=job.pk,
            payload={"job_id": str(job.pk), "workspace_id": str(workspace.pk), "requested_by_id": user.pk},
            available_at=now,
        )
        response = Response(
            {
                "job_id": str(job.pk),
                "status": job.status,
                "correlation_id": str(job.correlation_id),
                "poll_after_ms": 1200,
            },
            status=202,
        )
        return remember_response(
            workspace, "hierarchy.propose_attach", idempotency_key, fingerprint, response
        )


def create_onboarding_job(*, workspace, user, session, idempotency_key):
    from onboarding.models import OnboardingSession

    request_data = {
        "focus_objective_id": str(session.focus_objective_id),
        "brain_dump": session.brain_dump,
    }
    with transaction.atomic():
        fingerprint, replay = replay_or_lock(
            workspace, "onboarding.proposal", idempotency_key, request_data
        )
        if replay:
            return replay
        existing = ProposalJob.objects.filter(
            workspace=workspace,
            kind=ProposalJob.KIND_ONBOARDING,
            idempotency_key=idempotency_key,
        ).first()
        if existing:
            if existing.request_hash != fingerprint:
                return Response(IDEMPOTENCY_CONFLICT, status=409)
            response = Response(
                {"job_id": str(existing.pk), "status": existing.status, "correlation_id": str(existing.correlation_id), "poll_after_ms": 1200},
                status=202,
            )
            return remember_response(workspace, "onboarding.proposal", idempotency_key, fingerprint, response)

        now = timezone.now()
        job = ProposalJob.objects.create(
            workspace=workspace,
            requested_by=user,
            kind=ProposalJob.KIND_ONBOARDING,
            child_id=None,
            parent_id=None,
            idempotency_key=idempotency_key,
            request_hash=fingerprint,
            source_revisions=_revision_snapshot(workspace),
            input_data=request_data,
            onboarding_session_id=session.pk,
            available_at=now,
            prompt_version="onboarding-v1",
        )
        OutboxEvent.objects.create(
            workspace=workspace,
            event_type="proposal_requested",
            aggregate_id=job.pk,
            payload={"job_id": str(job.pk), "workspace_id": str(workspace.pk), "requested_by_id": user.pk},
            available_at=now,
        )
        session.step = OnboardingSession.STEP_PROPOSAL
        session.proposal_job_id = job.pk
        session.save(update_fields=["step", "proposal_job_id", "updated_at"])
        response = Response(
            {"job_id": str(job.pk), "status": job.status, "correlation_id": str(job.correlation_id), "poll_after_ms": 1200},
            status=202,
        )
        return remember_response(workspace, "onboarding.proposal", idempotency_key, fingerprint, response)


def reserve_ai_attempt(user_id: int) -> tuple[bool, str]:
    """Atomically reserve one provider attempt against both configured AI caps."""
    from django.contrib.auth import get_user_model
    from accounts.models import Profile

    User = get_user_model()
    with transaction.atomic():
        user = User.objects.select_for_update().get(pk=user_id)
        try:
            user_timezone = user.profile.timezone
        except Profile.DoesNotExist:
            user_timezone = settings.TIME_ZONE
        with timezone.override(user_timezone):
            today = timezone.localdate()
        subscription = ensure_subscription(user)
        cap = int(getattr(settings, "GLOBAL_AI_DAILY_CAP", 0) or 0)
        month_start = today.replace(day=1)
        row, _created = UsageDay.objects.get_or_create(user=user, day=today)
        row = UsageDay.objects.select_for_update().get(pk=row.pk)
        if cap > 0 and row.ai_count >= cap:
            return False, "ai_daily"
        monthly_cap = subscription.plan.monthly_ai_limit
        if getattr(settings, "ENFORCE_PLAN_LIMITS", False) and monthly_cap:
            month_count = UsageDay.objects.filter(user=user, day__gte=month_start).aggregate(
                total=Sum("ai_count")
            )["total"] or 0
            if month_count >= monthly_cap:
                return False, "ai_monthly"
        UsageDay.objects.filter(pk=row.pk).update(ai_count=F("ai_count") + 1)
        return True, ""


def _mark_outbox(job: ProposalJob, *, status: str, available_at=None, error_code="") -> None:
    event = OutboxEvent.objects.filter(workspace=job.workspace, aggregate_id=job.pk).first()
    if event is None:
        return
    event.status = status
    event.available_at = available_at or timezone.now()
    event.last_error_code = error_code[:48]
    if status == OutboxEvent.STATUS_CONSUMED:
        event.consumed_at = timezone.now()
    event.save(update_fields=["status", "available_at", "last_error_code", "consumed_at"])


def _record_provider_usage(job: ProposalJob, workspace: Workspace, payload: dict) -> None:
    usage = payload.pop("_provider_usage", {}) if isinstance(payload, dict) else {}
    if not usage:
        return
    job.provider_usage = usage
    job.save(update_fields=["provider_usage", "updated_at"])
    record_usage_event(
        user=job.requested_by,
        workspace=workspace,
        provider="openai",
        service="llm",
        model=usage.get("model") or payload.get("model") or settings.OPENAI_LLM_MODEL_EASY,
        requested_model=payload.get("model") or "",
        request_id=usage.get("request_id", ""),
        decision_key=job.kind,
        correlation_id=str(job.correlation_id),
        usage=usage,
    )


def _record_decision_trace(*, job: ProposalJob, workspace: Workspace, payload: dict, draft: Draft) -> None:
    from ai.proposals import link_draft_decisions
    link_draft_decisions(draft)


def _finish_failure(job_id, *, error_code: str, retryable: bool, user_id: int) -> str:
    now = timezone.now()
    with transaction.atomic():
        job = ProposalJob.objects.select_for_update().filter(pk=job_id, requested_by_id=user_id).first()
        if job is None or job.status != ProposalJob.STATUS_RUNNING or job.claim_token != _claim.get():
            return "finished"
        if job.provider_dispatched_at and retryable:
            retryable = False
            error_code = "provider_delivery_unknown"
            job.status = ProposalJob.STATUS_DEAD
            job.completed_at = now
            job.lease_expires_at = None
            job.error_code = error_code
            job.input_data = {}
            job.save(update_fields=["status", "completed_at", "lease_expires_at", "error_code", "input_data", "updated_at"])
            _mark_outbox(job, status=OutboxEvent.STATUS_DEAD, error_code=error_code)
            return "failed"
        if retryable and job.attempts < job.max_attempts:
            delay = RETRY_DELAYS[min(job.attempts - 1, len(RETRY_DELAYS) - 1)]
            job.status = ProposalJob.STATUS_RETRY_WAIT
            job.available_at = now + timedelta(seconds=delay)
            job.lease_expires_at = None
            job.error_code = error_code
            job.save(update_fields=["status", "available_at", "lease_expires_at", "error_code", "updated_at"])
            _mark_outbox(job, status=OutboxEvent.STATUS_PENDING, available_at=job.available_at, error_code=error_code)
            return "retry"
        job.status = ProposalJob.STATUS_DEAD if retryable else ProposalJob.STATUS_FAILED
        job.completed_at = now
        job.lease_expires_at = None
        job.error_code = error_code
        job.input_data = {}
        job.save(update_fields=["status", "completed_at", "lease_expires_at", "error_code", "input_data", "updated_at"])
        _mark_outbox(job, status=OutboxEvent.STATUS_DEAD if retryable else OutboxEvent.STATUS_CONSUMED, error_code=error_code)
    logger.warning("proposal_job_failed", extra={"job_id": str(job_id), "error_code": error_code})
    return "failed"


def process_attach_job(job_id: str, workspace_id: str, requested_by_id: int) -> str:
    from ai.runtime import provider_guard
    claim_token = uuid.uuid4()
    token = _claim.set(claim_token)
    try:
        with provider_guard(lambda: _dispatch_guard(job_id, requested_by_id, claim_token)):
            return _process_attach_job(job_id, workspace_id, requested_by_id, claim_token)
    finally:
        _claim.reset(token)


def _process_attach_job(job_id: str, workspace_id: str, requested_by_id: int, claim_token) -> str:
    with database_context(user_id=requested_by_id):
        now = timezone.now()
        with transaction.atomic():
            job = ProposalJob.objects.select_for_update().filter(
                pk=job_id, workspace_id=workspace_id, requested_by_id=requested_by_id
            ).first()
            if job is None:
                return "missing"
            if job.status in {ProposalJob.STATUS_SUCCEEDED, ProposalJob.STATUS_FAILED, ProposalJob.STATUS_DEAD}:
                return job.status
            if job.available_at > now:
                return job.status
            if job.status == ProposalJob.STATUS_RUNNING and job.lease_expires_at and job.lease_expires_at > now:
                return "leased"
            if job.status == ProposalJob.STATUS_RUNNING and job.provider_dispatched_at:
                job.status = ProposalJob.STATUS_DEAD
                job.error_code = "provider_delivery_unknown"
                job.input_data = {}
                job.completed_at = now
                job.lease_expires_at = None
                job.save(update_fields=["status", "error_code", "input_data", "completed_at", "lease_expires_at", "updated_at"])
                _mark_outbox(job, status=OutboxEvent.STATUS_DEAD, error_code=job.error_code)
                return "failed"
            if job.attempts >= job.max_attempts:
                job.status = ProposalJob.STATUS_DEAD
                job.error_code = "attempt_limit_reached"
                job.input_data = {}
                job.completed_at = now
                job.lease_expires_at = None
                job.save(update_fields=["status", "error_code", "input_data", "completed_at", "lease_expires_at", "updated_at"])
                _mark_outbox(job, status=OutboxEvent.STATUS_DEAD, error_code="attempt_limit_reached")
                return "failed"
            job.status = ProposalJob.STATUS_RUNNING
            job.claim_token = claim_token
            job.attempts += 1
            job.started_at = job.started_at or now
            job.lease_expires_at = now + WORKER_LEASE
            job.error_code = ""
            job.save(update_fields=["status", "claim_token", "attempts", "started_at", "lease_expires_at", "error_code", "updated_at"])
            snapshot = job.source_revisions
            child_id, parent_id = job.child_id, job.parent_id
            previous_draft_id = job.previous_draft_id
            correlation_id = job.correlation_id
            job_kind = job.kind
            input_data = job.input_data
            onboarding_session_id = job.onboarding_session_id

        try:
            workspace = Workspace.objects.get(pk=workspace_id, owner_id=requested_by_id)
            if job_kind in {ProposalJob.KIND_PERSONAL_INTERVIEW, ProposalJob.KIND_PERSONAL_AUTOFILL}:
                return _process_personal_job(job, workspace, claim_token)
            if job_kind != ProposalJob.KIND_GOAL_SUGGESTION and not _source_is_current(workspace, snapshot):
                _finish_failure(job_id, error_code="stale_source", retryable=False, user_id=requested_by_id)
                return "failed"
            if job_kind == ProposalJob.KIND_GOAL_SUGGESTION:
                from analytics.flags import is_feature_enabled
                if not is_feature_enabled(workspace, "goal_suggestions"):
                    _finish_failure(job_id, error_code="flag_disabled", retryable=False, user_id=requested_by_id)
                    return "failed"
                from graph.goal_suggestions import choose_candidate
                child = WorkItem.objects.get(pk=child_id, workspace=workspace, okr_level=WorkItem.OKR_TASK)
                if child.parent_id or child.status not in WorkItem.STATUS_ACTIVE or child.updated_at.isoformat() != snapshot.get(str(child.pk)):
                    _finish_failure(job_id, error_code="stale_source", retryable=False, user_id=requested_by_id)
                    return "failed"
                candidate, confidence, reason = choose_candidate(child)
                decision_metadata = {}
                if candidate is None:
                    allowed, cap_error = reserve_ai_attempt(requested_by_id)
                    if not allowed:
                        _finish_failure(job_id, error_code=cap_error, retryable=False, user_id=requested_by_id)
                        return "failed"
                    from graph.goal_suggestions import propose_goal_suggestion
                    _dispatch_guard(job_id, requested_by_id, claim_token)
                    candidate, confidence, reason, decision_metadata = propose_goal_suggestion(child, return_metadata=True)
                    if candidate is None:
                        WorkItem.objects.filter(pk=child.pk, workspace=workspace).update(
                            goal_suggestion_revision=child.updated_at.isoformat()
                        )
                        _finish_failure(job_id, error_code="no_match", retryable=False, user_id=requested_by_id)
                        return "failed"
                snapshot = {str(child.pk): child.updated_at.isoformat(), str(candidate.pk): candidate.updated_at.isoformat()}
                ancestor = candidate.parent
                while ancestor is not None:
                    snapshot[str(ancestor.pk)] = ancestor.updated_at.isoformat()
                    ancestor = ancestor.parent
                payload = {"action": "reparent", "child_id": str(child.pk), "parent_id": str(candidate.pk), "confidence": confidence, "reason": reason[:240], "source": input_data.get("source", "capture"), **decision_metadata}
                draft_kind = Draft.KIND_GOAL_SUGGESTION
                draft_source = "goal_suggestion"
                validator = "goal_suggestion_v1"
            elif job_kind == ProposalJob.KIND_ATTACH:
                child = WorkItem.objects.get(pk=child_id, workspace=workspace)
                parent = WorkItem.objects.get(pk=parent_id, workspace=workspace)
                if child.pk == parent.pk or child.would_cycle(parent):
                    _finish_failure(job_id, error_code="invalid_hierarchy", retryable=False, user_id=requested_by_id)
                    return "failed"
                previous = None
                if previous_draft_id:
                    previous = Draft.objects.filter(
                        pk=previous_draft_id, workspace=workspace, kind=Draft.KIND_ATTACH
                    ).first()
                    if previous is None:
                        _finish_failure(job_id, error_code="previous_proposal_missing", retryable=False, user_id=requested_by_id)
                        return "failed"
                allowed, cap_error = reserve_ai_attempt(requested_by_id)
                if not allowed:
                    _finish_failure(job_id, error_code=cap_error, retryable=False, user_id=requested_by_id)
                    return "failed"
                _dispatch_guard(job_id, requested_by_id, claim_token)
                payload = propose_attach(workspace, child=child, parent=parent, previous=previous)
                _record_provider_usage(job, workspace, payload)
                held = payload.get("_decision_summary", {}).get("mode") in {"hold", "ask_user"} and not payload.get("_decision_summary", {}).get("shadow", True)
                clean_ops = payload.get("ops", []) if held else sanitize_ops(payload.get("ops"), ws=workspace, child_id=str(child.pk), target_parent_id=str(parent.pk))
                payload["ops"] = clean_ops
                draft_kind = Draft.KIND_ATTACH
                draft_source = "hierarchy"
                validator = "sanitize_ops"
            elif job_kind == ProposalJob.KIND_ONBOARDING:
                from onboarding.models import OnboardingSession
                from onboarding.proposals import propose_onboarding_hierarchy, sanitize_onboarding_ops

                session = OnboardingSession.objects.select_related("focus_objective").get(
                    pk=onboarding_session_id, workspace=workspace, status=OnboardingSession.STATUS_IN_PROGRESS
                )
                focus = WorkItem.objects.get(
                    pk=input_data.get("focus_objective_id"),
                    workspace=workspace,
                    okr_level=WorkItem.OKR_OBJECTIVE,
                )
                if session.focus_objective_id != focus.pk or input_data.get("brain_dump") != session.brain_dump:
                    _finish_failure(job_id, error_code="onboarding_state_changed", retryable=False, user_id=requested_by_id)
                    return "failed"
                allowed, cap_error = reserve_ai_attempt(requested_by_id)
                if not allowed:
                    _finish_failure(job_id, error_code=cap_error, retryable=False, user_id=requested_by_id)
                    return "failed"
                _dispatch_guard(job_id, requested_by_id, claim_token)
                payload = propose_onboarding_hierarchy(
                    workspace=workspace, focus=focus, brain_dump=session.brain_dump
                )
                _record_provider_usage(job, workspace, payload)
                held = payload.get("_decision_summary", {}).get("mode") in {"hold", "ask_user"} and not payload.get("_decision_summary", {}).get("shadow", True)
                payload["ops"] = payload.get("ops", []) if held else sanitize_onboarding_ops(
                    payload.get("ops"),
                    workspace=workspace,
                    focus_id=str(focus.pk),
                    brain_dump=session.brain_dump,
                )
                draft_kind = Draft.KIND_ONBOARDING
                draft_source = "onboarding"
                validator = "sanitize_onboarding_ops"
            elif job_kind == ProposalJob.KIND_DECOMPOSITION:
                from execution.decomposition import (
                    DecompositionError,
                    _attachment_snapshot,
                    consecutive_partly,
                    partly_threshold,
                    propose_task_decomposition,
                    validate_task_titles,
                )
                from execution.models import Decomposition

                task = WorkItem.objects.select_related("parent").get(
                    pk=child_id, workspace=workspace, okr_level=WorkItem.OKR_TASK
                )
                if (
                    task.parent_id != parent_id
                    or task.parent is None
                    or task.parent.okr_level != WorkItem.OKR_INITIATIVE
                    or task.status not in WorkItem.STATUS_ACTIVE
                    or task.updated_at.isoformat() != input_data.get("expected_updated_at")
                ):
                    _finish_failure(job_id, error_code="stale_source", retryable=False, user_id=requested_by_id)
                    return "failed"
                partly_count, latest_partly_id = consecutive_partly(task)
                if partly_count < partly_threshold(workspace) or partly_count != input_data.get("partly_count"):
                    _finish_failure(job_id, error_code="stale_source", retryable=False, user_id=requested_by_id)
                    return "failed"
                attachments = _attachment_snapshot(workspace, task)
                if attachments != input_data.get("attachment_snapshot"):
                    _finish_failure(job_id, error_code="stale_source", retryable=False, user_id=requested_by_id)
                    return "failed"
                allowed, cap_error = reserve_ai_attempt(requested_by_id)
                if not allowed:
                    _finish_failure(job_id, error_code=cap_error, retryable=False, user_id=requested_by_id)
                    return "failed"
                _dispatch_guard(job_id, requested_by_id, claim_token)
                payload = propose_task_decomposition(
                    task=task,
                    initiative=task.parent,
                    source_body=input_data.get("source_body", ""),
                    partly_count=partly_count,
                )
                _record_provider_usage(job, workspace, payload)
                payload["attachment_snapshot"] = attachments
                payload["source_revision"] = task.updated_at.isoformat()
                payload["latest_evidence_id"] = latest_partly_id
                payload["recurrence"] = task.recurrence
                payload["decomposition_id"] = "pending"
                draft_kind = Draft.KIND_DECOMPOSITION
                draft_source = "execution"
                validator = "validate_task_titles"
            else:
                _finish_failure(job_id, error_code="unknown_job_kind", retryable=False, user_id=requested_by_id)
                return "failed"
        except LostJobClaim:
            return "finished"
        except AttachError as exc:
            retryable = exc.status in {502, 503}
            state = _finish_failure(
                job_id,
                error_code="provider_unavailable" if retryable else "invalid_proposal",
                retryable=retryable,
                user_id=requested_by_id,
            )
            return state
        except Exception:
            logger.exception("proposal_job_attempt_error", extra={"job_id": str(job_id), "correlation_id": str(correlation_id)})
            return _finish_failure(job_id, error_code="worker_error", retryable=True, user_id=requested_by_id)

        from analytics.events import record_product_event

        with transaction.atomic():
            job = ProposalJob.objects.select_for_update().get(
                pk=job_id, workspace_id=workspace_id, requested_by_id=requested_by_id
            )
            if job.status != ProposalJob.STATUS_RUNNING or job.claim_token != claim_token:
                return job.status
            workspace = Workspace.objects.get(pk=workspace_id, owner_id=requested_by_id)
            if job_kind == ProposalJob.KIND_DECOMPOSITION:
                workspace = Workspace.objects.select_for_update().get(pk=workspace.pk)
            if job_kind != ProposalJob.KIND_GOAL_SUGGESTION and _revision_snapshot_for_apply(workspace) != snapshot:
                job.status = ProposalJob.STATUS_FAILED
                job.error_code = "stale_source"
                job.input_data = {}
                job.completed_at = timezone.now()
                job.lease_expires_at = None
                job.save(update_fields=["status", "error_code", "input_data", "completed_at", "lease_expires_at", "updated_at"])
                _mark_outbox(job, status=OutboxEvent.STATUS_CONSUMED, error_code="stale_source")
                return "failed"
            if job_kind == ProposalJob.KIND_GOAL_SUGGESTION:
                current = {
                    str(row["id"]): row["updated_at"].isoformat()
                    for row in WorkItem.objects.filter(workspace=workspace, pk__in=list(snapshot)).values("id", "updated_at")
                }
                if current != snapshot:
                    job.status = ProposalJob.STATUS_FAILED
                    job.error_code = "stale_source"
                    job.input_data = {}
                    job.completed_at = timezone.now()
                    job.lease_expires_at = None
                    job.save(update_fields=["status", "error_code", "input_data", "completed_at", "lease_expires_at", "updated_at"])
                    _mark_outbox(job, status=OutboxEvent.STATUS_CONSUMED, error_code="stale_source")
                    return "failed"
            if job_kind == ProposalJob.KIND_DECOMPOSITION:
                from execution.decomposition import _attachment_snapshot, consecutive_partly, partly_threshold

                current_task = WorkItem.objects.select_related("parent").filter(
                    pk=child_id, workspace=workspace, okr_level=WorkItem.OKR_TASK,
                    status__in=WorkItem.STATUS_ACTIVE,
                ).first()
                current_count, current_evidence_id = consecutive_partly(current_task) if current_task else (0, None)
                current_attachments = _attachment_snapshot(workspace, current_task) if current_task else None
                if (
                    current_task is None
                    or current_task.parent_id != parent_id
                    or current_task.parent is None
                    or current_task.parent.okr_level != WorkItem.OKR_INITIATIVE
                    or current_task.parent.status not in WorkItem.STATUS_ACTIVE
                    or current_count != input_data.get("partly_count")
                    or current_count < partly_threshold(workspace)
                    or current_evidence_id != input_data.get("latest_evidence_id")
                    or current_attachments != input_data.get("attachment_snapshot")
                ):
                    job.status = ProposalJob.STATUS_FAILED
                    job.error_code = "stale_evidence"
                    job.input_data = {}
                    job.completed_at = timezone.now()
                    job.lease_expires_at = None
                    job.save(update_fields=["status", "error_code", "input_data", "completed_at", "lease_expires_at", "updated_at"])
                    _mark_outbox(job, status=OutboxEvent.STATUS_CONSUMED, error_code="stale_evidence")
                    return "failed"
            ttl = timedelta(minutes=getattr(settings, "DRAFT_TTL_MINUTES", 30))
            draft = Draft.objects.create(
                workspace=workspace,
                kind=draft_kind,
                payload=payload,
                expires_at=timezone.now() + ttl,
                schema_version=1,
                source=draft_source,
                validation={"valid": True, "validator": validator, "prompt_version": job.prompt_version},
                provenance={
                    "job_id": str(job.pk),
                    "correlation_id": str(job.correlation_id),
                    "provider": "openai",
                    "model": payload.get("model", ""),
                    "prompt_version": job.prompt_version,
                },
                source_revisions=snapshot,
            )
            _record_decision_trace(job=job, workspace=workspace, payload=payload, draft=draft)
            if job_kind == ProposalJob.KIND_DECOMPOSITION:
                from execution.models import Decomposition

                decomposition = Decomposition.objects.create(
                    workspace=workspace,
                    source_task_id=child_id,
                    source_evidence_id=input_data.get("latest_evidence_id"),
                    proposal_draft=draft,
                    trigger=Decomposition.TRIGGER_REPEATED_PARTLY,
                    status=Decomposition.STATUS_PROPOSED,
                    source_revision=task.updated_at,
                    attachment_snapshot=input_data["attachment_snapshot"],
                )
                draft.payload["decomposition_id"] = str(decomposition.pk)
                draft.save(update_fields=["payload"])
            job.status = ProposalJob.STATUS_SUCCEEDED
            job.result_draft = draft
            job.input_data = {}
            job.model = str(payload.get("model") or "")[:80]
            job.completed_at = timezone.now()
            job.lease_expires_at = None
            job.save(update_fields=["status", "result_draft", "model", "input_data", "completed_at", "lease_expires_at", "updated_at"])
            if job_kind == ProposalJob.KIND_ONBOARDING:
                session.proposal_draft = draft
                session.proposal_job_id = None
                session.step = OnboardingSession.STEP_PROPOSAL
                session.save(update_fields=["proposal_draft", "proposal_job_id", "step", "updated_at"])
            _mark_outbox(job, status=OutboxEvent.STATUS_CONSUMED)
            record_product_event(
                workspace,
                "proposal_created",
                event_key=f"proposal_created:{draft.pk}",
                entity_type="draft",
                entity_id=draft.pk,
                properties={"source": draft_source},
            )
            if job_kind == ProposalJob.KIND_DECOMPOSITION:
                record_product_event(
                    workspace,
                    "task_decomposition_offered",
                    event_key=f"task_decomposition_offered:{decomposition.pk}",
                    entity_type="work_item",
                    entity_id=decomposition.source_task_id,
                    properties={"partly_count": input_data.get("partly_count", 0)},
                )
        logger.info("proposal_job_succeeded", extra={"job_id": str(job_id), "correlation_id": str(correlation_id)})
        return "succeeded"


def _process_personal_job(job, workspace, claim_token):
    """Reuse the durable claim/outbox without retaining conversational payloads.

    Each provider request reserves its own budget. Handlers own their scoped
    source revision checks; a whole graph snapshot is unrelated to interviews.
    """
    from ai.runtime import provider_guard, usage_scope

    def guard():
        _dispatch_guard(job.pk, job.requested_by_id, claim_token)
        allowed, _ = reserve_ai_attempt(job.requested_by_id)
        if not allowed:
            raise RuntimeError("usage_limit_reached")

    try:
        with usage_scope(workspace, job.requested_by, job.kind, str(job.correlation_id)), provider_guard(guard):
            if job.kind == ProposalJob.KIND_PERSONAL_INTERVIEW:
                from interviews.services import process_interview_job
                result = process_interview_job(job)
            else:
                from automation.services import process_autofill_job
                result = process_autofill_job(job)
        # Results are pointers into scoped state; text stays in expiring tables.
        allowed_result_keys = {"session_id", "turn_id", "batch_id", "question_id", "status", "reason", "code"}
        result = {key: value for key, value in (result or {}).items() if key in allowed_result_keys and isinstance(value, (str, int, bool, type(None)))}
        with transaction.atomic():
            current = ProposalJob.objects.select_for_update().get(pk=job.pk, workspace=workspace)
            if current.status != ProposalJob.STATUS_RUNNING or current.claim_token != claim_token:
                return current.status
            current.status = ProposalJob.STATUS_SUCCEEDED
            current.result_data = result
            current.input_data = {}
            current.completed_at = timezone.now()
            current.lease_expires_at = None
            current.save(update_fields=["status", "result_data", "input_data", "completed_at", "lease_expires_at", "updated_at"])
            _mark_outbox(current, status=OutboxEvent.STATUS_CONSUMED)
        return "succeeded"
    except LostJobClaim:
        return "lost_claim"
    except Exception as exc:
        known = {"usage_limit_reached", "revision_conflict", "source_permission_changed", "provider_unavailable", "invalid_candidate", "provider_delivery_unknown", "interview_budget_exhausted"}
        code = str(getattr(exc, "code", "")) or (str(exc) if str(exc) in known else "provider_unavailable")
        current = ProposalJob.objects.filter(pk=job.pk).first()
        # Delivery cannot be retried when its outcome is unknown.
        unknown = bool(current and current.provider_dispatched_at and (getattr(exc, "status", None) in {None, 502, 504}) and code not in known - {"provider_unavailable"})
        return _finish_failure(job.pk, error_code=code, retryable=unknown, user_id=job.requested_by_id)


def public_job_payload(job: ProposalJob) -> dict:
    data = {
        "job_id": str(job.pk),
        "kind": job.kind,
        "status": job.status,
        "correlation_id": str(job.correlation_id),
        "error_code": job.error_code or None,
        "attempts": job.attempts,
    }
    if job.kind in {ProposalJob.KIND_PERSONAL_INTERVIEW, ProposalJob.KIND_PERSONAL_AUTOFILL}:
        data["result"] = job.result_data
    draft = job.result_draft
    if draft and job.status == ProposalJob.STATUS_SUCCEEDED:
        payload = draft.payload
        data["draft"] = {
            "draft_id": str(draft.pk),
            "kind": draft.kind,
            "proposal": {
                "action": payload.get("action"),
                "child_id": payload.get("child_id"),
                "parent_id": payload.get("parent_id"),
                "focus_id": payload.get("focus_id"),
                "reject_count": payload.get("reject_count", 0),
                "model": payload.get("model", ""),
                "reasoning_effort": payload.get("reasoning_effort", ""),
            "ops": payload.get("ops", []),
            "tasks": payload.get("tasks", []),
            "decomposition_id": payload.get("decomposition_id"),
            "source_task_id": payload.get("source_task_id"),
            "initiative_id": payload.get("initiative_id"),
            "attachment_snapshot": payload.get("attachment_snapshot", {}),
            "recurrence": payload.get("recurrence", "none"),
            "partly_count": payload.get("partly_count", 0),
            "reasoning": payload.get("reasoning", ""),
            },
            "expires_at": draft.expires_at.isoformat(),
            "needs_confirm": True,
            "decision": (draft.validation or {}).get("decision"),
        }
    return data
