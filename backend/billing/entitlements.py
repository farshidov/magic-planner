"""Central, data-preserving plan and entitlement resolution."""

from __future__ import annotations

from django.utils import timezone

FREE_ENTITLEMENTS = frozenset({"core_loop", "basic_weekly_review"})


def subscription_has_pro_access(subscription, *, now=None) -> bool:
    if subscription is None:
        return False
    now = now or timezone.now()
    plan_entitlements = set(subscription.plan.entitlements or [])
    if not plan_entitlements.difference(FREE_ENTITLEMENTS):
        return False
    if subscription.status == subscription.STATUS_TRIALING:
        return bool(subscription.trial_started_at and subscription.trial_ends_at and subscription.trial_ends_at > now)
    if subscription.status == subscription.STATUS_ACTIVE:
        return subscription.current_period_end is None or subscription.current_period_end > now
    if subscription.status == subscription.STATUS_CANCELED:
        # Stripe cancellation-at-period-end preserves access through the paid period.
        return bool(subscription.current_period_end and subscription.current_period_end > now)
    # No Pro access is granted while payment is past due or after expiry.
    return False


def _load_subscription(user):
    from .models import Subscription

    return Subscription.objects.select_related("plan").filter(user_id=user.pk).first()


def has_entitlement(user, entitlement: str, *, now=None) -> bool:
    """Free core entitlements are unconditional; Pro requires a valid term."""
    if entitlement in FREE_ENTITLEMENTS:
        return True
    subscription = _load_subscription(user)
    return subscription_has_pro_access(subscription, now=now) and entitlement in set(subscription.plan.entitlements or [])


def effective_plan(user, *, now=None):
    """Return the stored plan while valid, otherwise the Free plan without mutating history."""
    from .models import Plan

    subscription = _load_subscription(user)
    if subscription and subscription_has_pro_access(subscription, now=now):
        return subscription.plan
    free = Plan.objects.filter(slug="free").first()
    return free or (subscription.plan if subscription else None)
