"""Privacy-bounded event recording, independent from domain writes."""

import hashlib
import logging
import re
from collections.abc import Mapping

from django.db import connection, transaction
from django.utils import timezone

from .flags import FEATURE_FLAGS
from .models import ProductEvent

logger = logging.getLogger(__name__)

EVENT_NAMES = frozenset(
    {
        "account_created",
        "onboarding_started",
        "first_must_win_visible",
        "activation_achieved",
        "proposal_created",
        "proposal_accepted",
        "proposal_rejected",
        "primary_focus_set",
        "brain_dump_submitted",
        "hierarchy_draft_created",
        "hierarchy_draft_applied",
        "must_win_recommended",
        "must_win_changed",
        "must_win_committed",
        "focus_block_created",
        "focus_block_rescheduled",
        "focus_block_elapsed",
        "execution_started",
        "execution_confirmed",
        "execution_partly",
        "execution_not_started",
        "execution_corrected",
        "execution_undone",
        "must_win_completed",
        "task_decomposition_offered",
        "task_decomposition_accepted",
        "weekly_review_opened",
        "weekly_review_completed",
        "weekly_review_skipped",
        "micro_reflection_answered",
        "weekly_adjustment_applied",
        "experiment_proposed",
        "experiment_started",
        "experiment_completed",
        "experiment_evaluated",
        "calendar_connected",
        "calendar_sync_failed",
        "reconciliation_created",
        "reconciliation_resolved",
        "schedule_proposed",
        "schedule_confirmed",
        "push_sent",
        "push_opened",
        "pro_trial_offered",
        "pro_trial_started",
        "subscription_started",
        "subscription_cancelled",
    }
)

ENTITY_TYPES = frozenset(
    {"account", "work_item", "draft", "primary_focus", "commitment", "checkin", "focus_block", "experiment", "weekly_review", "schedule_proposal", "push_delivery"}
)
ENUM_PROPERTIES = {
    "level": frozenset({"objective", "key_result", "initiative", "task"}),
    "source": frozenset({"capture", "coach", "hierarchy", "manual", "user", "weekly_plan", "daily_recommendation", "recommendation", "onboarding", "system"}),
    "status": frozenset({"not_started", "in_progress", "done", "dropped"}),
    "result": frozenset({"done", "partly", "did_not_start"}),
    "duration_bucket": frozenset({"under_15", "15_30", "30_60", "over_60", "unknown"}),
    "feature_key": frozenset(FEATURE_FLAGS),
    "delivery_kind": frozenset({"morning_digest", "night_summary", "item_reminder", "release_update"}),
}
BOOLEAN_PROPERTIES = frozenset({"accepted", "overridden", "fallback", "had_due_date", "used_voice", "enabled"})
COUNT_PROPERTIES = frozenset({"count", "edit_count"})
APP_VERSION_PATTERN = re.compile(r"^\d+\.\d+\.\d+(?:[-+][A-Za-z0-9.-]+)?$")


def _safe_properties(properties: Mapping | None) -> dict:
    if not properties:
        return {}
    if not isinstance(properties, Mapping):
        raise ValueError("Event properties must be a mapping")
    safe = {}
    for key, value in properties.items():
        if key in ENUM_PROPERTIES and isinstance(value, str) and value in ENUM_PROPERTIES[key]:
            safe[key] = value
        elif key in BOOLEAN_PROPERTIES and type(value) is bool:
            safe[key] = value
        elif key in COUNT_PROPERTIES and type(value) is int and 0 <= value <= 100:
            safe[key] = value
    return safe


def _request_metadata(request) -> tuple[str, str]:
    token = getattr(request, "auth", None) if request is not None else None
    jti = token.get("jti", "") if hasattr(token, "get") else ""
    session_ref = hashlib.sha256(str(jti).encode()).hexdigest() if jti else ""
    app_version = request.headers.get("X-App-Version", "") if request is not None else ""
    if not APP_VERSION_PATTERN.fullmatch(app_version):
        app_version = ""
    return session_ref, app_version


def record_product_event(
    workspace,
    event_name: str,
    *,
    event_key: str = "",
    entity_type: str = "",
    entity_id=None,
    properties: Mapping | None = None,
    request=None,
) -> None:
    """Schedule a bounded server event after the surrounding write commits."""
    if event_name not in EVENT_NAMES:
        raise ValueError("Unknown product event")
    if event_key and len(event_key) > 128:
        raise ValueError("Event key is too long")
    if entity_type and entity_type not in ENTITY_TYPES:
        raise ValueError("Unknown event entity type")
    safe_properties = _safe_properties(properties)
    session_ref, app_version = _request_metadata(request)
    workspace_id = workspace.pk
    user_id = workspace.owner_id
    entity_id = str(entity_id) if entity_id else None

    def save_event():
        values = {
            "user_id": user_id,
            "event_name": event_name,
            "occurred_at": timezone.now(),
            "session_id": session_ref,
            "app_version": app_version,
            "entity_type": entity_type,
            "entity_id": entity_id,
            "properties": safe_properties,
        }
        try:
            with transaction.atomic():
                if connection.vendor == "postgresql":
                    with connection.cursor() as cursor:
                        cursor.execute("SELECT set_config('app.user_id', %s, true)", [str(user_id)])
                        cursor.execute("SELECT set_config('app.is_staff', '0', true)")
                if event_key:
                    ProductEvent.objects.get_or_create(
                        workspace_id=workspace_id,
                        event_key=event_key,
                        defaults=values,
                    )
                else:
                    ProductEvent.objects.create(workspace_id=workspace_id, **values)
        except Exception:
            # Analytics is best-effort and must not roll back a domain mutation.
            logger.exception("Could not persist product event %s", event_name)

    transaction.on_commit(save_event, robust=True)
