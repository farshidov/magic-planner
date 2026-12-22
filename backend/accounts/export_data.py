"""Explicit, workspace-scoped account export with a deny-by-default field map."""

from __future__ import annotations

import json

from django.core.serializers.json import DjangoJSONEncoder
from django.db.models import Count, Sum
from django.utils import timezone

from analytics.models import ProductEvent, WorkspaceFeatureFlag
from billing.models import AiUsageDay, AiUsageEvent, BillingProviderEvent, Subscription, UsageDay
from execution.models import Decomposition, DecompositionResult, ExecutionRecord, FocusBlock
from graph.models import Draft, Memory, PackInstall, Preference, TranscriptSnippet, WorkItem, Workspace
from jobs.models import ProposalJob
from onboarding.models import OnboardingSession
from planning.models import (
    ExperimentAction,
    PrimaryFocusAssignment,
    ScheduleProposal,
    SchedulingPreference,
    StrategyExperiment,
    StrategyExperimentEvaluation,
    StrategicCommitment,
    WeeklyReview,
)
from semantic_judgments.models import DecisionAttempt, DecisionSignal, SemanticJudgment, SemanticUsageDay
from .models import AccountDeletionRequest, Profile
from push_notifications.models import ItemPushDelivery


# Only user-owned domain values belong here. Auth tokens, email challenges,
# idempotency material, OAuth state/tokens, provider event identifiers,
# webhook bodies, push endpoints/keys, and third-party calendar content stay out.
WORKSPACE_EXPORTS = (
    ("pack_installs", PackInstall, ("id", "pack", "installed_at")),
    ("work_items", WorkItem, (
        "id", "title", "body", "parent_id", "okr_level", "is_project", "status",
        "due_on", "defer_on", "start_on", "end_on", "remind_time", "theme", "priority",
        "okr_status", "urgency", "importance", "estimated_minutes", "metric_target",
        "metric_current", "metric_unit", "metric_current_changed_at", "user_pin_rank",
        "recurrence", "recurrence_anchor", "goal_suggestion_revision", "created_at", "updated_at",
    )),
    ("drafts", Draft, (
        "id", "kind", "payload", "schema_version", "source", "validation", "provenance",
        "source_revisions", "expires_at", "applied_at", "applied_item_id", "created_at",
    )),
    ("preferences", Preference, ("id", "key", "value", "updated_at")),
    ("memories", Memory, (
        "id", "memory_class", "status", "content", "source", "confidence", "created_at", "updated_at",
    )),
    ("transcript_snippets", TranscriptSnippet, ("id", "text", "created_at", "expires_at")),
    ("product_events", ProductEvent, (
        "id", "event_name", "event_version", "occurred_at", "app_version",
        "entity_type", "entity_id", "properties",
    )),
    ("feature_flags", WorkspaceFeatureFlag, ("id", "key", "enabled", "created_at", "updated_at")),
    ("item_push_deliveries", ItemPushDelivery, (
        "id", "work_item_id", "source_local_date", "event_kind", "planned_for", "timezone_name",
        "status", "attempt_started_at", "sent_at", "error_code", "created_at",
    )),
    ("primary_focus_assignments", PrimaryFocusAssignment, (
        "id", "objective_id", "source", "started_at", "ended_at", "created_at",
    )),
    ("commitments", StrategicCommitment, (
        "id", "date", "task_id", "primary_focus_assignment_id", "status", "source",
        "rescheduled_from_id", "rescheduled_to_id", "planned_at", "completed_at", "created_at", "updated_at",
    )),
    ("scheduling_preferences", SchedulingPreference, (
        "id", "working_windows", "protected_windows", "minimum_focus_minutes", "weekly_focus_days",
        "created_at", "updated_at",
    )),
    ("schedule_proposals", ScheduleProposal, (
        "id", "week_start", "timezone_name", "status", "proposal_data", "expires_at",
        "accepted_at", "created_at", "updated_at",
    )),
    ("weekly_reviews", WeeklyReview, (
        "id", "week_start", "timezone_name", "status", "reflection_answer", "reviewed_at",
        "created_at", "updated_at",
    )),
    ("strategy_experiments", StrategyExperiment, (
        "id", "key_result_id", "title", "hypothesis", "success_signal_text", "success_signal_schema",
        "lifecycle", "evaluation", "started_at", "review_at", "ended_at",
        "key_result_current_at_start", "key_result_target_at_start", "evidence_summary", "created_at", "updated_at",
    )),
    ("experiment_actions", ExperimentAction, (
        "id", "experiment_id", "work_item_id", "ordinal", "role", "created_at",
    )),
    ("experiment_evaluations", StrategyExperimentEvaluation, (
        "id", "experiment_id", "sequence", "evaluation", "evidence_summary", "evidence_snapshot", "evaluated_at",
    )),
    ("focus_blocks", FocusBlock, (
        "id", "task_id", "strategic_commitment_id", "scheduled_start", "scheduled_end", "timezone_name",
        "status", "source", "sync_version", "last_synced_at", "created_at", "updated_at",
    )),
    ("execution_records", ExecutionRecord, (
        "id", "task_id", "commitment_id", "kind", "result", "actual_minutes",
        "estimated_minutes_snapshot", "duration_source", "friction", "reported_at", "reported_on",
        "expected_revision", "resulting_revision", "previous_status", "previous_commitment_status",
        "previous_commitment_completed_at", "previous_focus_block_status", "focus_block_id",
        "corrects_id", "reverses_id", "spawned_item_id", "created_at",
    )),
    ("decompositions", Decomposition, (
        "id", "source_task_id", "source_evidence_id", "proposal_draft_id", "trigger", "status",
        "source_revision", "attachment_snapshot", "created_at", "accepted_at",
    )),
    ("decomposition_results", DecompositionResult, ("id", "decomposition_id", "generated_task_id", "ordinal"), "decomposition__workspace_id"),
    ("onboarding", OnboardingSession, (
        "id", "status", "step", "focus_objective_id", "brain_dump", "manual_key_result", "manual_initiative",
        "manual_metric_target", "manual_metric_unit", "proposal_draft_id", "proposal_job_id",
        "first_must_win_visible_at", "completed_at", "started_at", "updated_at",
    )),
    ("proposal_jobs", ProposalJob, (
        "id", "kind", "status", "child_id", "parent_id", "previous_draft_id", "source_revisions",
        "input_data", "onboarding_session_id", "attempts", "max_attempts", "available_at",
        "started_at", "completed_at", "error_code", "provider", "model", "prompt_version",
        "created_at", "updated_at",
    )),
    ("semantic_judgments", SemanticJudgment, (
        "id", "use_case", "subject_id", "local_date", "context_version", "policy_version",
        "requested_model", "returned_model", "status", "answers", "input_tokens", "output_tokens",
        "elapsed_ms", "error_code", "user_overrode_deterministic_pick", "override_recorded_at",
        "started_at", "completed_at", "created_at",
    )),
    ("semantic_usage", SemanticUsageDay, ("id", "day", "request_count", "input_tokens", "output_tokens", "updated_at")),
    ("decision_attempts", DecisionAttempt, (
        "id", "decision_key", "subject_type", "subject_id", "attempt", "status", "context_version",
        "context_hash", "policy_version", "state_snapshot", "candidate", "answers", "gate", "outcome",
        "user_action", "llm_model", "jev_model", "draft_id", "run_id", "actor", "questions", "error_code", "elapsed_ms", "created_at", "updated_at",
    )),
    ("decision_signals", DecisionSignal, (
        "id", "decision_key", "value", "source", "status", "confidence", "observations",
        "last_observed_at", "kind", "scope_key", "outcome", "value_hash", "created_at", "updated_at",
    )),
    ("ai_usage_events", AiUsageEvent, (
        "id", "provider", "service", "model", "requested_model", "request_id", "decision_key",
        "correlation_id", "status", "error_code", "usage_source", "input_tokens", "output_tokens", "reasoning_tokens",
        "cached_input_tokens", "cache_write_tokens", "total_tokens", "duration_seconds", "cost_microusd",
        "currency", "pricing_version", "call_duration_ms", "created_at",
    )),
    ("ai_usage_days", AiUsageDay, (
        "id", "day", "provider", "service", "model", "request_count", "input_tokens", "output_tokens",
        "reasoning_tokens", "cached_input_tokens", "cache_write_tokens", "duration_seconds", "cost_microusd", "call_duration_ms", "unknown_usage_count", "unconfirmed_count", "unpriced_count", "updated_at",
    )),
)


def _rows(model, workspace_id, fields, workspace_lookup="workspace_id"):
    return list(model.objects.filter(**{workspace_lookup: workspace_id}).order_by("pk").values(*fields))


def build_account_export(user) -> dict:
    workspace = Workspace.objects.filter(owner_id=user.pk).first()
    profile = Profile.objects.filter(user_id=user.pk).first()
    subscription = Subscription.objects.filter(user_id=user.pk).select_related("plan").first()
    deletion = AccountDeletionRequest.objects.filter(
        user_id=user.pk, status__in=["scheduled", "blocked", "processing"]
    ).order_by("-requested_at").first()

    result = {
        "format": "planner-account-export",
        "schema_version": 1,
        "exported_at": timezone.now(),
        "account": {
            "email": user.email,
            "created_at": user.date_joined,
            "phone": getattr(profile, "phone", ""),
            "timezone": getattr(profile, "timezone", "Asia/Tehran"),
            "quiet_start": getattr(profile, "quiet_start", None),
            "quiet_end": getattr(profile, "quiet_end", None),
            "morning_start": getattr(profile, "morning_start", None),
            "morning_end": getattr(profile, "morning_end", None),
            "daily_push_enabled": getattr(profile, "daily_push_enabled", False),
            "morning_digest_enabled": getattr(profile, "morning_digest_enabled", False),
            "morning_digest_time": getattr(profile, "morning_digest_time", None),
            "night_summary_enabled": getattr(profile, "night_summary_enabled", False),
            "night_summary_time": getattr(profile, "night_summary_time", None),
            "snooze_default_minutes": getattr(profile, "snooze_default_minutes", None),
        },
        "workspace": None,
        "domain": {},
        "billing": {},
        "external_integrations": {
            "google_calendar": "OAuth credentials and externally-owned calendar records are not included. Planner does not delete events or calendars in Google.",
            "web_push": "Browser endpoints and encryption keys are excluded; device-side subscriptions are managed by the browser.",
            "billing_provider": "Provider identifiers, payment instruments, raw callbacks, and legally retained billing records are excluded.",
        },
        "excluded": [
            "passwords, access/refresh tokens, sessions, email challenges, CSRF material",
            "OAuth state, access/refresh tokens, watch secrets, provider event identifiers, and external calendar event content",
            "push endpoints and encryption keys, raw payment webhooks, provider credentials, and internal idempotency/security hashes",
        ],
    }
    if workspace:
        result["workspace"] = {
            "id": workspace.pk,
            "name": workspace.name,
            "last_focus_id": workspace.last_focus_id,
            "created_at": workspace.created_at,
            "updated_at": workspace.updated_at,
        }
        result["domain"] = {}
        for export_spec in WORKSPACE_EXPORTS:
            key, model, fields = export_spec[:3]
            workspace_lookup = export_spec[3] if len(export_spec) == 4 else "workspace_id"
            result["domain"][key] = _rows(model, workspace.pk, fields, workspace_lookup)
    result["domain"]["deletion_request"] = ({
        "status": deletion.status,
        "requested_at": deletion.requested_at,
        "scheduled_for": deletion.scheduled_for,
        "blocker_code": deletion.blocker_code,
    } if deletion else None)

    if subscription:
        result["billing"]["subscription"] = {
            "plan": subscription.plan.slug,
            "status": subscription.status,
            "started_at": subscription.started_at,
            "trial_started_at": subscription.trial_started_at,
            "trial_ends_at": subscription.trial_ends_at,
            "current_period_start": subscription.current_period_start,
            "current_period_end": subscription.current_period_end,
            "cancel_at_period_end": subscription.cancel_at_period_end,
            "provider": subscription.provider,
        }
    result["billing"]["usage_days"] = list(
        UsageDay.objects.filter(user_id=user.pk).order_by("day").values("day", "request_count", "ai_count")
    )
    from django.db.models import Q
    from django.db.models.functions import TruncMonth

    result["billing"]["ai_usage_monthly"] = list(
        AiUsageEvent.objects.filter(user_id=user.pk).annotate(month=TruncMonth("created_at")).values(
            "month", "provider", "service", "model"
        ).annotate(
            **{f"{field}_unknown_requests": Count("id", filter=Q(**{f"{field}__isnull": True})) for field in (
                "input_tokens", "output_tokens", "reasoning_tokens", "cached_input_tokens", "cache_write_tokens", "duration_seconds", "call_duration_ms", "cost_microusd")},
            requests=Count("id"),
            input_tokens=Sum("input_tokens"),
            output_tokens=Sum("output_tokens"),
            unpriced_requests=Count("id", filter=Q(cost_microusd__isnull=True)),
            unconfirmed_requests=Count("id", filter=~Q(status="complete")),
            cost_microusd=Sum("cost_microusd"),
        ).order_by("month", "provider", "service", "model")
    )
    result["billing"]["provider_event_history"] = list(
        BillingProviderEvent.objects.filter(user_id=user.pk).order_by("processed_at").values(
            "event_type", "event_created_at", "status", "processed_at"
        )
    )
    return json.loads(json.dumps(result, cls=DjangoJSONEncoder))
