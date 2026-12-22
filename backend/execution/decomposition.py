from __future__ import annotations

import json
import re
import uuid
from datetime import timedelta, timezone as datetime_timezone

from django.db import transaction
from django.utils import timezone
from rest_framework.response import Response

from ai.router import choose_model

from analytics.events import record_product_event
from graph.idempotency import IDEMPOTENCY_CONFLICT, remember_response, replay_or_lock
from graph.models import Draft, Preference, WorkItem, Workspace
from jobs.models import OutboxEvent, ProposalJob
from planning.models import StrategicCommitment

from .models import Decomposition, DecompositionResult, ExecutionRecord, FocusBlock
from .history import resolve_effective_records

DEFAULT_PARTLY_THRESHOLD = 2
MIN_PARTLY_THRESHOLD = 2
MAX_PARTLY_THRESHOLD = 5


class DecompositionError(Exception):
    def __init__(self, code: str, detail: str, status_code: int = 409):
        self.code = code
        self.detail = detail
        self.status_code = status_code
        super().__init__(detail)


def partly_threshold(workspace: Workspace) -> int:
    row = Preference.objects.filter(workspace=workspace, key="decomposition_partly_threshold").first()
    try:
        value = int(row.value) if row else DEFAULT_PARTLY_THRESHOLD
    except (TypeError, ValueError):
        value = DEFAULT_PARTLY_THRESHOLD
    return min(MAX_PARTLY_THRESHOLD, max(MIN_PARTLY_THRESHOLD, value))


def _effective_records(task: WorkItem) -> list[ExecutionRecord]:
    """Resolve corrections and undo rows into the outcomes that still stand."""
    records = list(
        ExecutionRecord.objects.filter(task=task).order_by("reported_at", "created_at", "id")
    )
    return resolve_effective_records(records)


def consecutive_partly(task: WorkItem) -> tuple[int, str | None]:
    count = 0
    latest_id = None
    for row in reversed(_effective_records(task)):
        if row.result != ExecutionRecord.RESULT_PARTLY:
            break
        if count == 0:
            latest_id = str(row.pk)
        count += 1
    return count, latest_id


def _require_task(workspace: Workspace, task_id, *, lock=False) -> WorkItem:
    rows = WorkItem.objects.filter(workspace=workspace, pk=task_id, okr_level=WorkItem.OKR_TASK)
    if lock:
        rows = rows.select_for_update(of=("self",))
    task = rows.select_related("parent").first()
    if task is None:
        raise DecompositionError("task_unavailable", "این کار در دسترس نیست.", 404)
    if lock and task.parent_id:
        task.parent = WorkItem.objects.select_for_update().filter(
            workspace=workspace, pk=task.parent_id
        ).first()
    if task.parent_id is None or task.parent is None or task.parent.okr_level != WorkItem.OKR_INITIATIVE:
        raise DecompositionError("initiative_required", "برای خرد کردن، کار باید زیر یک ابتکار عمل باشد.", 409)
    if task.parent.status not in WorkItem.STATUS_ACTIVE:
        raise DecompositionError("initiative_inactive", "ابتکار عمل والد باید باز باشد تا کارهای هم‌سطح ساخته شوند.", 409)
    if task.status not in WorkItem.STATUS_ACTIVE:
        raise DecompositionError("task_not_active", "فقط کار باز را می‌توان به کارهای کوچک‌تر شکست.", 409)
    return task


def _attachment_snapshot(workspace: Workspace, task: WorkItem) -> dict:
    now = timezone.now()
    today = timezone.localdate(now)
    commitments = list(
        StrategicCommitment.objects.filter(
            workspace=workspace,
            task=task,
            date__gte=today,
            status__in=[StrategicCommitment.STATUS_PLANNED, StrategicCommitment.STATUS_ACTIVE],
        ).order_by("date", "id").values("id", "date", "status")
    )
    blocks = list(
        FocusBlock.objects.filter(
            workspace=workspace,
            task=task,
            status=FocusBlock.STATUS_PLANNED,
            scheduled_start__gt=now,
        ).order_by("scheduled_start", "id").values("id", "scheduled_start", "scheduled_end", "sync_version")
    )
    return {
        "commitments": [
            {"id": str(row["id"]), "date": row["date"].isoformat(), "status": row["status"]}
            for row in commitments
        ],
        "future_focus_blocks": [
            {
                "id": str(row["id"]),
                "scheduled_start": row["scheduled_start"].isoformat(),
                "scheduled_end": row["scheduled_end"].isoformat(),
                "sync_version": row["sync_version"],
            }
            for row in blocks
        ],
        "recurrence": task.recurrence,
    }


def suggestion(workspace: Workspace, task_id) -> dict:
    task = WorkItem.objects.filter(workspace=workspace, pk=task_id, okr_level=WorkItem.OKR_TASK).select_related("parent").first()
    if task is None:
        raise DecompositionError("task_unavailable", "این کار در دسترس نیست.", 404)
    count, latest_id = consecutive_partly(task)
    threshold = partly_threshold(workspace)
    continued = bool(
        latest_id
        and Preference.objects.filter(
            workspace=workspace,
            key=f"decomp_continue_{task.pk}",
            value=latest_id,
        ).exists()
    )
    reason = None
    if task.status not in WorkItem.STATUS_ACTIVE:
        reason = "task_not_active"
    elif task.parent_id is None or task.parent.okr_level != WorkItem.OKR_INITIATIVE:
        reason = "initiative_required"
    elif task.parent.status not in WorkItem.STATUS_ACTIVE:
        reason = "initiative_inactive"
    return {
        "task_id": str(task.pk),
        "consecutive_partly": count,
        "threshold": threshold,
        "eligible": count >= threshold and reason is None,
        "continued": continued,
        "reason": reason,
        "latest_evidence_id": latest_id,
        "source_revision": task.updated_at.isoformat(),
    }


@transaction.atomic
def continue_as_is(workspace: Workspace, task_id, evidence_id: str, expected_updated_at) -> dict:
    Workspace.objects.select_for_update().get(pk=workspace.pk)
    task = _require_task(workspace, task_id, lock=True)
    if task.updated_at != expected_updated_at:
        raise DecompositionError("stale_revision", "کار هم‌زمان تغییر کرده است؛ دوباره بررسی کنید.")
    count, latest_id = consecutive_partly(task)
    if count < partly_threshold(workspace) or latest_id != str(evidence_id):
        raise DecompositionError("stale_evidence", "گزارش‌های اجرا تغییر کرده‌اند؛ دوباره بررسی کنید.")
    Preference.objects.update_or_create(
        workspace=workspace,
        key=f"decomp_continue_{task.pk}",
        defaults={"value": latest_id},
    )
    return {"ok": True, "continued": True, "latest_evidence_id": latest_id}


@transaction.atomic
def set_partly_threshold(workspace: Workspace, value: int) -> int:
    if value < MIN_PARTLY_THRESHOLD or value > MAX_PARTLY_THRESHOLD:
        raise DecompositionError("threshold_out_of_range", "آستانه باید بین ۲ و ۵ باشد.", 400)
    Workspace.objects.select_for_update().get(pk=workspace.pk)
    Preference.objects.update_or_create(
        workspace=workspace,
        key="decomposition_partly_threshold",
        defaults={"value": str(value)},
    )
    return value


def create_proposal_job(*, workspace, user, task_id, expected_updated_at, idempotency_key):
    from .services import _stale

    with transaction.atomic():
        workspace = Workspace.objects.select_for_update().get(pk=workspace.pk)
        task = _require_task(workspace, task_id, lock=True)
        try:
            _stale(task, expected_updated_at)
        except Exception as exc:
            raise DecompositionError("stale_revision", str(exc), 409) from exc
        count, latest_id = consecutive_partly(task)
        if count < partly_threshold(workspace):
            raise DecompositionError("threshold_not_reached", "هنوز به آستانهٔ پیشنهاد خرد کردن نرسیده است.", 409)
        request_data = {"task_id": str(task.pk), "expected_updated_at": expected_updated_at.isoformat()}
        fingerprint, replay = replay_or_lock(workspace, "execution.decomposition.propose", idempotency_key, request_data)
        if replay:
            return replay
        existing = ProposalJob.objects.filter(
            workspace=workspace,
            kind=ProposalJob.KIND_DECOMPOSITION,
            idempotency_key=idempotency_key,
        ).first()
        if existing:
            if existing.request_hash != fingerprint:
                return Response(IDEMPOTENCY_CONFLICT, status=409)
            response = Response({"job_id": str(existing.pk), "status": existing.status, "correlation_id": str(existing.correlation_id), "poll_after_ms": 1200}, status=202)
            return remember_response(workspace, "execution.decomposition.propose", idempotency_key, fingerprint, response)

        now = timezone.now()
        job = ProposalJob.objects.create(
            workspace=workspace,
            requested_by=user,
            kind=ProposalJob.KIND_DECOMPOSITION,
            child_id=task.pk,
            parent_id=task.parent_id,
            idempotency_key=idempotency_key,
            request_hash=fingerprint,
            source_revisions={
                str(row["id"]): row["updated_at"].isoformat()
                for row in workspace.items.values("id", "updated_at")
            },
            input_data={
                **request_data,
                "expected_updated_at": expected_updated_at.astimezone(datetime_timezone.utc).isoformat(),
                "source_title": task.title,
                "source_body": task.body,
                "initiative_title": task.parent.title,
                "partly_count": count,
                "latest_evidence_id": latest_id,
                "attachment_snapshot": _attachment_snapshot(workspace, task),
                "recurrence": task.recurrence,
            },
            available_at=now,
            prompt_version="decomposition-v1",
        )
        OutboxEvent.objects.create(
            workspace=workspace,
            event_type="proposal_requested",
            aggregate_id=job.pk,
            payload={"job_id": str(job.pk), "workspace_id": str(workspace.pk), "requested_by_id": user.pk},
            available_at=now,
        )
        response = Response({"job_id": str(job.pk), "status": job.status, "correlation_id": str(job.correlation_id), "poll_after_ms": 1200}, status=202)
        return remember_response(workspace, "execution.decomposition.propose", idempotency_key, fingerprint, response)


@transaction.atomic
def apply_decomposition(*, workspace, user, decomposition_id, values, key, request):
    workspace = Workspace.objects.select_for_update().get(pk=workspace.pk)
    decomposition = Decomposition.objects.select_for_update(of=("self",)).select_related("source_task", "proposal_draft").filter(
        pk=decomposition_id, workspace=workspace
    ).first()
    if decomposition is None:
        raise DecompositionError("decomposition_unavailable", "پیشنهاد خرد کردن پیدا نشد.", 404)
    payload = {
        "decomposition_id": str(decomposition.pk),
        "tasks": values["tasks"],
        "confirm_source_plan_handling": values["confirm_source_plan_handling"],
    }
    fingerprint, replay = replay_or_lock(workspace, "execution.decomposition.apply", key, payload)
    if replay:
        return replay
    if decomposition.status == Decomposition.STATUS_ACCEPTED:
        response = Response({"ok": True, "already_applied": True, "task_ids": list(decomposition.results.values_list("generated_task_id", flat=True))})
        return remember_response(workspace, "execution.decomposition.apply", key, fingerprint, response)
    if decomposition.status != Decomposition.STATUS_PROPOSED:
        raise DecompositionError("decomposition_unavailable", "این پیشنهاد دیگر در دسترس نیست.")
    draft = decomposition.proposal_draft
    if draft is None or draft.is_expired():
        raise DecompositionError("proposal_expired", "پیشنهاد منقضی شده؛ دوباره درخواست کنید.")
    decision = (draft.validation or {}).get("decision")
    if decision and (not decision.get("shadow") or decision.get("code_blocked")) and decision.get("mode") in {"hold", "ask_user"} and not values.get("resolve_decision"):
        raise DecompositionError("decision_resolution_required", decision.get("clarification_question", "پیشنهاد به بررسی شما نیاز دارد."), 409)

    source = _require_task(workspace, decomposition.source_task_id, lock=True)
    if str(source.parent_id) != str(draft.payload.get("initiative_id")):
        raise DecompositionError("parent_changed", "ابتکار عمل والد تغییر کرده است؛ دوباره پیشنهاد بگیرید.")
    if source.updated_at != decomposition.source_revision:
        raise DecompositionError("stale_revision", "کار از زمان پیشنهاد تغییر کرده است؛ دوباره پیشنهاد بگیرید.")
    current_partly_count, current_evidence_id = consecutive_partly(source)
    if (
        current_partly_count < partly_threshold(workspace)
        or current_evidence_id != (str(decomposition.source_evidence_id) if decomposition.source_evidence_id else None)
    ):
        raise DecompositionError("stale_evidence", "گزارش‌های اجرا تغییر کرده‌اند؛ دوباره پیشنهاد بگیرید.")
    attachment_now = _attachment_snapshot(workspace, source)
    if attachment_now != decomposition.attachment_snapshot:
        raise DecompositionError("source_plans_changed", "برنامه‌های متصل به کار تغییر کرده‌اند؛ دوباره پیشنهاد بگیرید.")
    if (attachment_now["commitments"] or attachment_now["future_focus_blocks"] or attachment_now["recurrence"] != WorkItem.RECUR_NONE) and not values["confirm_source_plan_handling"]:
        raise DecompositionError("source_plan_confirmation_required", "تأیید کنید که تعهدها و زمان‌های آیندهٔ کار اصلی لغو می‌شوند و تکرار به کارهای تازه منتقل نمی‌شود.", 400)
    if not draft.is_expired() and draft.applied_at:
        raise DecompositionError("decomposition_unavailable", "این پیشنهاد قبلاً اعمال شده است.")

    titles = validate_task_titles(values["tasks"])
    now = timezone.now()
    created = []
    for ordinal, title in enumerate(titles, start=1):
        item = WorkItem.objects.create(
            workspace=workspace,
            parent_id=source.parent_id,
            okr_level=WorkItem.OKR_TASK,
            title=title,
            status=WorkItem.STATUS_NOT_STARTED,
            recurrence=WorkItem.RECUR_NONE,
        )
        DecompositionResult.objects.create(decomposition=decomposition, generated_task=item, ordinal=ordinal)
        created.append(item)
    future_ids = [row["id"] for row in attachment_now["future_focus_blocks"]]
    for block in FocusBlock.objects.select_for_update().filter(workspace=workspace, pk__in=future_ids):
        block.status = FocusBlock.STATUS_CANCELLED
        block.sync_version += 1
        block.save(update_fields=["status", "sync_version", "updated_at"])
        from calendar_sync.mirror import queue_focus_block_mirror

        queue_focus_block_mirror(block)
    commitment_ids = [row["id"] for row in attachment_now["commitments"]]
    for commitment in StrategicCommitment.objects.select_for_update().filter(
        workspace=workspace, pk__in=commitment_ids,
        status__in=[StrategicCommitment.STATUS_PLANNED, StrategicCommitment.STATUS_ACTIVE],
    ):
        commitment.status = StrategicCommitment.STATUS_CANCELLED
        commitment.save(update_fields=["status", "updated_at"])
        record_product_event(
            workspace,
            "must_win_changed",
            event_key=f"decomposition_commitment_cancelled:{commitment.pk}",
            entity_type="commitment",
            entity_id=commitment.pk,
            properties={"source": commitment.source, "reason": "task_decomposed"},
            request=request,
        )

    source.status = WorkItem.STATUS_DECOMPOSED
    source.save(update_fields=["status", "updated_at"])
    decomposition.status = Decomposition.STATUS_ACCEPTED
    decomposition.accepted_at = now
    decomposition.save(update_fields=["status", "accepted_at"])
    draft.applied_at = now
    draft.idempotency_key = key
    draft.save(update_fields=["applied_at", "idempotency_key"])
    from semantic_judgments.learning import record_draft_outcome
    record_draft_outcome(draft, action="edit" if titles != draft.payload.get("tasks") else "accept", accepted={"tasks": titles})
    record_product_event(
        workspace,
        "task_decomposition_accepted",
        event_key=f"task_decomposition_accepted:{decomposition.pk}",
        entity_type="work_item",
        entity_id=source.pk,
        properties={"created_task_count": len(created), "partly_count": draft.payload.get("partly_count", 0)},
        request=request,
    )
    response = Response({"ok": True, "source_task_id": str(source.pk), "source_status": source.status, "task_ids": [str(item.pk) for item in created]}, status=201)
    return remember_response(workspace, "execution.decomposition.apply", key, fingerprint, response)


@transaction.atomic
def reject_decomposition(*, workspace, decomposition_id):
    workspace = Workspace.objects.select_for_update().get(pk=workspace.pk)
    decomposition = Decomposition.objects.select_for_update(of=("self",)).select_related("proposal_draft").filter(
        pk=decomposition_id, workspace=workspace
    ).first()
    if decomposition is None:
        raise DecompositionError("decomposition_unavailable", "پیشنهاد خرد کردن پیدا نشد.", 404)
    if decomposition.status == Decomposition.STATUS_ACCEPTED:
        raise DecompositionError("decomposition_already_applied", "پیشنهاد پذیرفته‌شده را نمی‌توان رد کرد.")
    if decomposition.status != Decomposition.STATUS_REJECTED:
        decomposition.status = Decomposition.STATUS_REJECTED
        decomposition.save(update_fields=["status"])
        if decomposition.proposal_draft and not decomposition.proposal_draft.applied_at:
            decomposition.proposal_draft.applied_at = timezone.now()
            decomposition.proposal_draft.save(update_fields=["applied_at"])
            from semantic_judgments.learning import record_draft_outcome
            record_draft_outcome(decomposition.proposal_draft, action="reject")
    return {"ok": True, "status": decomposition.status}


def validate_task_titles(raw) -> list[str]:
    if not isinstance(raw, list) or not 2 <= len(raw) <= 8:
        raise DecompositionError("proposal_invalid", "پیشنهاد باید بین ۲ تا ۸ کار داشته باشد.", 400)
    titles: list[str] = []
    normalized: set[str] = set()
    for value in raw:
        if not isinstance(value, str):
            raise DecompositionError("proposal_invalid", "عنوان هر کار باید متن باشد.", 400)
        title = re.sub(r"\s+", " ", value).strip()
        key = title.casefold()
        if not title or len(title) > 300 or key in normalized:
            raise DecompositionError("proposal_invalid", "عنوان‌ها باید یکتا و بین ۱ تا ۳۰۰ نویسه باشند.", 400)
        titles.append(title)
        normalized.add(key)
    return titles


def propose_task_decomposition(*, task: WorkItem, initiative: WorkItem, source_body: str, partly_count: int, llm=None) -> dict:
    from ai.proposals import decision_metadata, propose_json
    from graph.attach import AttachError, _parse_json_object
    from graph.attach_llm import AttachLLMError, ProviderResult, complete_json

    context = {
        "source_task": {"title": task.title, "details": (source_body or "")[:3000]},
        "initiative": initiative.title,
        "consecutive_partly_reports": partly_count,
        "requirements": {
            "tasks": "ordered list of 2 to 8 concise sibling-task titles",
            "scope": "cover only the source task; do not add a new hierarchy level or invent unrelated work",
            "completion": "each suggested task should have a clear, independently finishable outcome",
        },
    }
    parsed = propose_json(
            workspace=task.workspace, decision_key="proposal.task_decomposition", observed=context,
            explicit={"source_task_id": str(task.pk), "initiative_id": str(initiative.pk)}, subject_id=str(task.pk),
            graph=[{"id": str(task.pk), "title": task.title[:300]}, {"id": str(initiative.pk), "title": initiative.title[:300]}],
            messages=[
                {"role": "system", "content": "Break one oversized task into a small sequence of concrete sibling tasks. Return a JSON object with tasks (array of strings) and reasoning (string). Do not emit IDs, parent IDs, dates, recurrence, commitment or progress values."},
                {"role": "user", "content": json.dumps(context, ensure_ascii=False)},
            ],
            validator=lambda data: {"tasks": validate_task_titles(data.get("tasks")), "reasoning": str(data.get("reasoning") or "")[:500]},
            llm=llm or (lambda **kwargs: complete_json(return_result=True, **kwargs)),
        )
    tasks = parsed.get("tasks") or []
    return {
        "action": "decompose",
        "source_task_id": str(task.pk),
        "initiative_id": str(initiative.pk),
        "tasks": tasks,
        "reasoning": str(parsed.get("reasoning") or "").strip()[:500],
        "model": parsed.get("_actual_model") or choose_model("easy").model,
        "reasoning_effort": "medium",
        "partly_count": partly_count,
        **decision_metadata(parsed),
    }
