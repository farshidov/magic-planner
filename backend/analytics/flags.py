"""Independent, default-off feature gates for unfinished product waves."""

from django.conf import settings

from .models import WorkspaceFeatureFlag

FEATURE_FLAGS = (
    "simplified_shell",
    "goal_suggestions",
    "today_primary_focus",
    "weekly_planning",
    "focus_blocks",
    "task_decomposition",
    "execution_calibration",
    "jev_semantics",
    "calendar_sync",
    "calendar_mirroring",
    "confirmed_scheduling",
    "strategy_experiments",
    "web_push",
    "scheduled_item_push",
    "release_push",
    "contextual_trial",
    "durable_proposals",
    "core_onboarding",
)

# Shipped features that are on unless a workspace switches them off explicitly.
DEFAULT_ON_FLAGS = frozenset({"web_push", "scheduled_item_push", "release_push"})

PRO_FEATURE_ENTITLEMENTS = {
    "task_decomposition": "advanced_ai_recommendations",
    "execution_calibration": "personal_estimation_calibration",
    "jev_semantics": "advanced_ai_recommendations",
    "calendar_sync": "calendar_integration",
    "calendar_mirroring": "calendar_reconciliation",
    "confirmed_scheduling": "calendar_auto_schedule",
    "strategy_experiments": "strategy_experiments",
}


def _entitled_features(workspace, values: dict[str, bool]) -> dict[str, bool]:
    if not getattr(settings, "BILLING_ENFORCE_ENTITLEMENTS", False):
        return values
    from billing.entitlements import has_entitlement

    for key, entitlement in PRO_FEATURE_ENTITLEMENTS.items():
        if values.get(key):
            values[key] = has_entitlement(workspace.owner, entitlement)
    return values


def get_feature_snapshot(workspace) -> dict[str, bool]:
    values = {key: key in DEFAULT_ON_FLAGS for key in FEATURE_FLAGS}
    for key, enabled in WorkspaceFeatureFlag.objects.filter(
        workspace=workspace, key__in=FEATURE_FLAGS
    ).values_list("key", "enabled"):
        values[key] = enabled
    return _entitled_features(workspace, values)


def is_feature_enabled(workspace, key: str) -> bool:
    if key not in FEATURE_FLAGS:
        return False
    stored = WorkspaceFeatureFlag.objects.filter(workspace=workspace, key=key).values_list("enabled", flat=True).first()
    enabled = (key in DEFAULT_ON_FLAGS) if stored is None else bool(stored)
    entitlement = PRO_FEATURE_ENTITLEMENTS.get(key)
    if enabled and entitlement and getattr(settings, "BILLING_ENFORCE_ENTITLEMENTS", False):
        from billing.entitlements import has_entitlement

        return has_entitlement(workspace.owner, entitlement)
    return enabled
