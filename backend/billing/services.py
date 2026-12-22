from __future__ import annotations

from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from accounts.services import ensure_subscription
from analytics.flags import is_feature_enabled
from analytics.models import ProductEvent
from analytics.events import record_product_event
from billing.entitlements import effective_plan, subscription_has_pro_access

from .checkout import has_current_stripe_subscription
from .models import CheckoutReservation, Plan, Subscription
from graph.models import Workspace

def _pro_plan() -> Plan | None:
    return Plan.objects.filter(slug="pro", is_active=True).first()


def _meaningful_need(workspace: Workspace, activation_at) -> str:
    """Return a bounded reason only when a real, post-activation need exists."""
    from calendar_sync.models import CalendarReconciliationCase
    from planning.models import StrategyExperiment, WeeklyReview

    if CalendarReconciliationCase.objects.filter(
        workspace=workspace,
        status=CalendarReconciliationCase.STATUS_OPEN,
        created_at__gte=activation_at,
    ).exists():
        return "calendar_conflict"
    if WeeklyReview.objects.filter(
        workspace=workspace,
        status=WeeklyReview.STATUS_COMPLETED,
        reviewed_at__gte=activation_at,
    ).exists():
        return "weekly_review"
    if StrategyExperiment.objects.filter(
        workspace=workspace,
        lifecycle__in=[StrategyExperiment.LIFECYCLE_DRAFT, StrategyExperiment.LIFECYCLE_ACTIVE],
        created_at__gte=activation_at,
    ).exists():
        return "strategy_experiment"
    return ""


def trial_offer(user, workspace: Workspace) -> dict:
    offer = {"eligible": False, "reason": "", "days": int(settings.PRO_TRIAL_DAYS)}
    if not settings.BILLING_ENFORCE_ENTITLEMENTS or not is_feature_enabled(workspace, "contextual_trial"):
        return offer
    activation = ProductEvent.objects.filter(
        workspace=workspace, event_name="activation_achieved"
    ).order_by("occurred_at").first()
    if activation is None:
        return offer
    sub = Subscription.objects.filter(user=user).select_related("plan").first()
    if sub and (sub.trial_started_at or sub.provider_subscription_id):
        return offer
    if sub and subscription_has_pro_access(sub):
        return offer
    reason = _meaningful_need(workspace, activation.occurred_at)
    if not reason:
        return offer
    offer.update(eligible=True, reason=reason)
    return offer


def billing_overview(user, workspace: Workspace) -> dict:
    sub = ensure_subscription(user)
    plan = effective_plan(user)
    offer = trial_offer(user, workspace)
    if offer["eligible"]:
        record_product_event(
            workspace,
            "pro_trial_offered",
            event_key=f"pro_trial_offered:{workspace.pk}:{offer['reason']}",
            entity_type="account",
        )

    pro = _pro_plan()
    key_configured = bool(
        settings.BILLING_LIVE_ENABLED
        and settings.BILLING_ENFORCE_ENTITLEMENTS
        and settings.BILLING_STRIPE_SECRET_KEY
        and settings.BILLING_STRIPE_WEBHOOK_SECRET
        and settings.PUBLIC_BASE_URL.startswith("https://")
    )

    def price_available(interval: str) -> bool:
        if not key_configured or not pro or not pro.commercially_eligible or not pro.currency:
            return False
        price_id = pro.stripe_price_id if interval == "monthly" else pro.stripe_annual_price_id
        amount = pro.monthly_price_minor if interval == "monthly" else pro.annual_price_minor
        return bool(price_id and amount is not None)

    completed_checkout = CheckoutReservation.objects.filter(subscription=sub, status="complete").exists()
    blocked_by_subscription = has_current_stripe_subscription(sub) or (
        completed_checkout and (not sub.provider_subscription_id or sub.status != Subscription.STATUS_EXPIRED)
    )

    try:
        trial_active = bool(
            sub.status == Subscription.STATUS_TRIALING
            and sub.trial_ends_at
            and sub.trial_ends_at > timezone.now()
        )
    except AttributeError:
        trial_active = False
    return {
        "plan": {"slug": plan.slug if plan else "free", "name": plan.name if plan else "رایگان"},
        "subscription": {
            "status": sub.status,
            "trial_started_at": sub.trial_started_at.isoformat() if sub.trial_started_at else None,
            "trial_ends_at": sub.trial_ends_at.isoformat() if sub.trial_ends_at else None,
            "current_period_end": sub.current_period_end.isoformat() if sub.current_period_end else None,
            "cancel_at_period_end": sub.cancel_at_period_end,
            "trial_active": trial_active,
        },
        "trial_offer": offer,
        "checkout": {
            "blocked_by_subscription": bool(blocked_by_subscription),
            "monthly_available": price_available("monthly"),
            "annual_available": price_available("annual"),
            "monthly_price_minor": pro.monthly_price_minor if price_available("monthly") else None,
            "annual_price_minor": pro.annual_price_minor if price_available("annual") else None,
            "currency": pro.currency if pro and key_configured and pro.commercially_eligible else "",
        },
        "portal_available": bool(
            key_configured
            and (sub.provider == Subscription.PROVIDER_STRIPE or blocked_by_subscription)
            and (sub.provider_customer_id or sub.stripe_customer_id)
        ),
    }


def start_pro_trial(user, workspace: Workspace) -> tuple[Subscription, bool]:
    """Start once on explicit request; repeat calls return the existing trial."""
    with transaction.atomic():
        sub = Subscription.objects.select_for_update().select_related("plan").get(user=user)
        now = timezone.now()
        if sub.trial_started_at:
            if sub.status == Subscription.STATUS_TRIALING and sub.trial_ends_at and sub.trial_ends_at > now:
                return sub, True
            raise ValueError("trial_already_used")
        if sub.provider_subscription_id or subscription_has_pro_access(sub, now=now):
            raise ValueError("trial_unavailable")
        if not trial_offer(user, workspace)["eligible"]:
            raise ValueError("trial_not_eligible")
        pro = _pro_plan()
        if pro is None:
            raise ValueError("trial_unavailable")
        sub.plan = pro
        sub.status = Subscription.STATUS_TRIALING
        sub.trial_started_at = now
        sub.trial_ends_at = now + timedelta(days=int(settings.PRO_TRIAL_DAYS))
        sub.cancel_at_period_end = False
        sub.save(update_fields=[
            "plan", "status", "trial_started_at", "trial_ends_at", "cancel_at_period_end",
        ])
        record_product_event(
            workspace,
            "pro_trial_started",
            event_key=f"pro_trial_started:{sub.pk}",
            entity_type="account",
        )
        return sub, False
