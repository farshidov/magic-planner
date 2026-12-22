from __future__ import annotations

import logging
import time

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import F
from django.utils import timezone

from analytics.flags import is_feature_enabled
from billing.ai_usage import record_usage_event
from graph.models import WorkItem
from jobs.services import database_context

from .context import build_must_win_state
from .models import SemanticJudgment, SemanticUsageDay
from .questions import CONTEXT_VERSION, POLICY_VERSION, questions_for_initiatives

logger = logging.getLogger(__name__)
USE_CASE = SemanticJudgment.USE_CASE_MUST_WIN


def _record_error(row, code, *, elapsed_ms=None):
    SemanticJudgment.objects.filter(
        pk=row.pk,
        status__in=[SemanticJudgment.STATUS_PENDING, SemanticJudgment.STATUS_RUNNING],
    ).update(
        status=SemanticJudgment.STATUS_FAILED,
        error_code=code,
        elapsed_ms=elapsed_ms,
        completed_at=timezone.now(),
    )
    logger.info("jev_shadow_failed", extra={"judgment_id": str(row.pk), "error_code": code})


def _answer_json(response):
    result = {}
    for name, answer in response.answers.items():
        value = {"type": answer.type}
        if answer.type == "noul":
            value["probability"] = float(answer.noul)
            value["confidence"] = None
        elif answer.type == "choice":
            value.update(
                choice=answer.choice,
                confidence=float(answer.confidence),
                probabilities={key: float(probability) for key, probability in answer.probabilities.items()},
            )
        elif answer.type == "score":
            value.update(
                score=float(answer.score),
                confidence=float(answer.confidence),
                probabilities={key: float(probability) for key, probability in answer.probabilities.items()},
            )
        result[name] = value
    return result


def enqueue_must_win_shadow(workspace, user, task: WorkItem, day):
    """Persist one version-bound shadow job; it cannot influence Today or authorize writes."""
    if not settings.TYPESAFE_API_KEY or not is_feature_enabled(workspace, "jev_semantics"):
        return None
    built = build_must_win_state(workspace, task, day)
    if built is None:
        return None
    state, options, context_hash = built
    if SemanticJudgment.objects.filter(
        workspace=workspace,
        use_case=USE_CASE,
        subject_id=task.pk,
        local_date=day,
        context_hash=context_hash,
    ).exists():
        return None

    local_today = timezone.localdate()
    with transaction.atomic():
        usage, _ = SemanticUsageDay.objects.select_for_update().get_or_create(
            workspace=workspace, day=local_today
        )
        if usage.request_count >= settings.TYPESAFE_DAILY_SHADOW_CAP:
            return None
        try:
            row = SemanticJudgment.objects.create(
                workspace=workspace,
                requested_by=user,
                use_case=USE_CASE,
                subject_id=task.pk,
                local_date=day,
                context_hash=context_hash,
                context_version=CONTEXT_VERSION,
                policy_version=POLICY_VERSION,
                requested_model=settings.TYPESAFE_MODEL,
            )
        except IntegrityError:
            return None
        usage.request_count = F("request_count") + 1
        usage.save(update_fields=["request_count", "updated_at"])

    from .tasks import evaluate_must_win_shadow_task

    def dispatch():
        try:
            evaluate_must_win_shadow_task.apply_async(
                args=[str(row.pk), str(workspace.pk), str(user.pk), str(task.pk), day.isoformat()]
            )
        except Exception as exc:
            with database_context(user_id=user.pk):
                _record_error(row, "queue_unavailable")
            logger.warning(
                "jev_shadow_queue_unavailable",
                extra={"judgment_id": str(row.pk), "exception_type": type(exc).__name__},
            )

    transaction.on_commit(dispatch)
    return row


def evaluate_must_win_shadow(*, judgment_id, workspace_id, user_id, task_id, day):
    """Run one fresh-context, asynchronous judgment and persist only typed answers/metadata."""
    from datetime import date

    from .client import evaluate_state

    with database_context(user_id=user_id), transaction.atomic():
        row = SemanticJudgment.objects.select_for_update().filter(
            pk=judgment_id, workspace_id=workspace_id, requested_by_id=user_id
        ).first()
        if row is None or row.status != SemanticJudgment.STATUS_PENDING:
            return False
        if not settings.TYPESAFE_API_KEY or not is_feature_enabled(row.workspace, "jev_semantics"):
            row.status = SemanticJudgment.STATUS_FAILED
            row.error_code = "provider_or_feature_unavailable"
            row.completed_at = timezone.now()
            row.save(update_fields=["status", "error_code", "completed_at"])
            return False
        task = WorkItem.objects.filter(pk=task_id, workspace_id=workspace_id).select_related(
            "parent__parent__parent"
        ).first()
        if task is None:
            row.status = SemanticJudgment.STATUS_STALE
            row.error_code = "subject_unavailable"
            row.completed_at = timezone.now()
            row.save(update_fields=["status", "error_code", "completed_at"])
            return False
        try:
            state, options, current_hash = build_must_win_state(
                row.workspace, task, date.fromisoformat(day)
            )
        except (TypeError, ValueError):
            state = options = current_hash = None
        if not current_hash or current_hash != row.context_hash:
            row.status = SemanticJudgment.STATUS_STALE
            row.error_code = "context_changed"
            row.completed_at = timezone.now()
            row.save(update_fields=["status", "error_code", "completed_at"])
            return False
        row.status = SemanticJudgment.STATUS_RUNNING
        row.started_at = timezone.now()
        row.save(update_fields=["status", "started_at"])
        workspace = row.workspace

    started = time.perf_counter()
    try:
        from ai.runtime import usage_scope
        with database_context(user_id=user_id), usage_scope(workspace=workspace, user=workspace.owner, decision_key=USE_CASE, correlation_id=str(row.pk)):
            response = evaluate_state(state, questions_for_initiatives(options))
        answers = _answer_json(response)
        usage = getattr(response, "usage", None)
        input_tokens = getattr(usage, "input_tokens", None) if usage else None
        output_tokens = getattr(usage, "output_tokens", None) if usage else None
        reasoning_tokens = getattr(usage, "reasoning_tokens", None) if usage else None
        cached_input_tokens = getattr(usage, "cached_input_tokens", None) if usage else None
        cache_write_tokens = getattr(usage, "cache_write_tokens", None) if usage else None
        elapsed_ms = min(2_147_483_647, max(0, int((time.perf_counter() - started) * 1000)))
    except Exception as exc:
        elapsed_ms = min(2_147_483_647, max(0, int((time.perf_counter() - started) * 1000)))
        status_code = getattr(exc, "status_code", None)
        code = "rate_limited" if status_code == 429 else "provider_timeout" if "timeout" in type(exc).__name__.lower() else "provider_error"
        with database_context(user_id=user_id):
            _record_error(row, code, elapsed_ms=elapsed_ms)
        return False

    with database_context(user_id=user_id), transaction.atomic():
        row = SemanticJudgment.objects.select_for_update().filter(pk=judgment_id).first()
        if row is None or row.status != SemanticJudgment.STATUS_RUNNING:
            return False
        row.status = SemanticJudgment.STATUS_COMPLETE
        row.returned_model = str(getattr(response, "model", "") or "")[:80]
        row.answers = answers
        row.input_tokens = input_tokens
        row.output_tokens = output_tokens
        row.elapsed_ms = elapsed_ms
        row.completed_at = timezone.now()
        row.save(update_fields=[
            "status", "returned_model", "answers", "input_tokens", "output_tokens", "elapsed_ms", "completed_at"
        ])
        usage_day = timezone.localdate()
        usage_row, _ = SemanticUsageDay.objects.select_for_update().get_or_create(
            workspace_id=workspace_id, day=usage_day
        )
        SemanticUsageDay.objects.filter(pk=usage_row.pk).update(
            input_tokens=F("input_tokens") + int(input_tokens or 0),
            output_tokens=F("output_tokens") + int(output_tokens or 0),
        )
    logger.info(
        "jev_shadow_complete",
        extra={"judgment_id": str(row.pk), "model": row.returned_model, "elapsed_ms": elapsed_ms},
    )
    return True


def record_deterministic_override(workspace, day, chosen_task_id):
    """Measure a user's explicit departure from the deterministic daily pick during shadowing."""
    return SemanticJudgment.objects.filter(
        workspace=workspace,
        use_case=USE_CASE,
        local_date=day,
        status__in=[SemanticJudgment.STATUS_PENDING, SemanticJudgment.STATUS_RUNNING, SemanticJudgment.STATUS_COMPLETE],
        user_overrode_deterministic_pick=False,
    ).exclude(subject_id=chosen_task_id).update(
        user_overrode_deterministic_pick=True, override_recorded_at=timezone.now()
    )
