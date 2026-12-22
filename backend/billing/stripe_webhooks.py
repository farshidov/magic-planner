from __future__ import annotations

import hashlib
import hmac
import json
import time
from datetime import datetime, timezone as dt_timezone

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from accounts.services import ensure_subscription
from billing.models import BillingProviderEvent, CheckoutReservation, Plan, Subscription
from jobs.services import database_context


def verify_stripe_signature(raw_body: bytes, signature_header: str, *, now: int | None = None) -> bool:
    secret = settings.BILLING_STRIPE_WEBHOOK_SECRET
    if not secret or not signature_header:
        return False
    timestamp = None
    signatures = []
    for part in signature_header.split(","):
        key, separator, value = part.strip().partition("=")
        if not separator:
            continue
        if key == "t":
            try:
                timestamp = int(value)
            except ValueError:
                return False
        elif key == "v1":
            signatures.append(value)
    if timestamp is None or not signatures:
        return False
    now = int(time.time()) if now is None else now
    tolerance = max(1, int(getattr(settings, "BILLING_STRIPE_SIGNATURE_TOLERANCE_SECONDS", 300)))
    if abs(now - timestamp) > tolerance:
        return False
    signed = str(timestamp).encode("ascii") + b"." + raw_body
    expected = hmac.new(secret.encode("utf-8"), signed, hashlib.sha256).hexdigest()
    return any(hmac.compare_digest(expected, candidate) for candidate in signatures)


def _epoch(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        return None
    try:
        return datetime.fromtimestamp(value, tz=dt_timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


def _object(event: dict) -> dict:
    data = event.get("data")
    obj = data.get("object") if isinstance(data, dict) else None
    return obj if isinstance(obj, dict) else {}


def _subscription_id(event_type: str, obj: dict) -> str:
    if event_type.startswith("customer.subscription."):
        return str(obj.get("id") or "")[:120]
    direct = obj.get("subscription")
    if isinstance(direct, dict):
        direct = direct.get("id")
    if direct:
        return str(direct)[:120]
    parent = obj.get("parent")
    details = parent.get("subscription_details") if isinstance(parent, dict) else None
    nested = details.get("subscription") if isinstance(details, dict) else None
    if isinstance(nested, dict):
        nested = nested.get("id")
    return str(nested or "")[:120]


def _user_for_event(event_type: str, obj: dict):
    from django.contrib.auth import get_user_model

    User = get_user_model()
    metadata = obj.get("metadata") if isinstance(obj.get("metadata"), dict) else {}
    raw_user_id = metadata.get("user_id") or obj.get("client_reference_id")
    if raw_user_id:
        try:
            user = User.objects.filter(pk=int(raw_user_id), is_active=True).first()
            if user:
                return user
        except (TypeError, ValueError, OverflowError):
            pass
    sub_id = _subscription_id(event_type, obj)
    customer_id = obj.get("customer")
    if isinstance(customer_id, dict):
        customer_id = customer_id.get("id")
    identity = Q()
    if sub_id:
        identity |= Q(provider_subscription_id=sub_id)
    if customer_id:
        identity |= Q(provider_customer_id=str(customer_id))
    subscription = Subscription.objects.filter(
        provider=Subscription.PROVIDER_STRIPE,
    ).filter(identity).select_related("user").first() if identity else None
    return subscription.user if subscription and subscription.user.is_active else None


def _normalized_snapshot(event_type: str, obj: dict) -> dict:
    customer = obj.get("customer")
    if isinstance(customer, dict):
        customer = customer.get("id")
    status = obj.get("status") if event_type.startswith("customer.subscription.") else ""
    return {
        "provider": "stripe",
        "object_id": str(obj.get("id") or "")[:120],
        "subscription_id": _subscription_id(event_type, obj),
        "customer_id": str(customer or "")[:120],
        "status": str(status or "")[:24],
        "period_start": _epoch(obj.get("current_period_start")).isoformat() if _epoch(obj.get("current_period_start")) else "",
        "period_end": _epoch(obj.get("current_period_end")).isoformat() if _epoch(obj.get("current_period_end")) else "",
        "trial_start": _epoch(obj.get("trial_start")).isoformat() if _epoch(obj.get("trial_start")) else "",
        "trial_end": _epoch(obj.get("trial_end")).isoformat() if _epoch(obj.get("trial_end")) else "",
        "cancel_at_period_end": bool(obj.get("cancel_at_period_end")) if event_type.startswith("customer.subscription.") else False,
    }


def _set_subscription(user, event_type: str, obj: dict, event_created_at):
    sub = ensure_subscription(user)
    sub = Subscription.objects.select_for_update().select_related("plan").get(pk=sub.pk)
    if sub.provider_event_created_at and event_created_at and event_created_at <= sub.provider_event_created_at:
        return sub, BillingProviderEvent.STATUS_OUT_OF_ORDER

    snapshot = _normalized_snapshot(event_type, obj)
    if (
        sub.provider_subscription_id and snapshot["subscription_id"]
        and snapshot["subscription_id"] != sub.provider_subscription_id
        and (event_type == "invoice.payment_failed" or event_type == "customer.subscription.deleted")
    ):
        return sub, BillingProviderEvent.STATUS_IGNORED
    pro = Plan.objects.filter(slug="pro").first()
    free = Plan.objects.filter(slug="free").first()
    sub.provider = Subscription.PROVIDER_STRIPE
    if snapshot["customer_id"]:
        sub.provider_customer_id = snapshot["customer_id"]
        sub.stripe_customer_id = snapshot["customer_id"]

    if event_type.startswith("customer.subscription."):
        sub.provider_subscription_id = snapshot["subscription_id"]
        sub.current_period_start = _epoch(obj.get("current_period_start"))
        sub.current_period_end = _epoch(obj.get("current_period_end"))
        sub.cancel_at_period_end = bool(obj.get("cancel_at_period_end"))
        trial_start = _epoch(obj.get("trial_start"))
        trial_end = _epoch(obj.get("trial_end"))
        if trial_start and not sub.trial_started_at:
            sub.trial_started_at = trial_start
        sub.trial_ends_at = trial_end
        stripe_status = str(obj.get("status") or "")
        if event_type == "customer.subscription.deleted":
            sub.status = Subscription.STATUS_EXPIRED
            if free:
                sub.plan = free
            sub.cancel_at_period_end = False
        elif stripe_status == "trialing" and pro:
            sub.status = Subscription.STATUS_TRIALING
            sub.plan = pro
        elif stripe_status == "active" and pro:
            sub.status = Subscription.STATUS_ACTIVE
            sub.plan = pro
        elif stripe_status in {"past_due", "unpaid", "incomplete", "paused"}:
            sub.status = Subscription.STATUS_PAST_DUE
        elif stripe_status == "canceled":
            has_remaining_term = bool(sub.current_period_end and sub.current_period_end > timezone.now())
            sub.status = Subscription.STATUS_CANCELED if has_remaining_term else Subscription.STATUS_EXPIRED
            if not has_remaining_term and free:
                sub.plan = free
        else:
            sub.status = Subscription.STATUS_EXPIRED
            if free:
                sub.plan = free
    elif event_type == "invoice.payment_failed":
        sub.status = Subscription.STATUS_PAST_DUE
    else:
        return sub, BillingProviderEvent.STATUS_IGNORED

    sub.provider_event_created_at = event_created_at
    fields = [
        "provider", "provider_customer_id", "stripe_customer_id", "provider_event_created_at",
        "status", "plan", "current_period_start", "current_period_end", "cancel_at_period_end",
        "trial_started_at", "trial_ends_at", "provider_subscription_id",
    ]
    sub.save(update_fields=fields)
    return sub, BillingProviderEvent.STATUS_PROCESSED


def process_stripe_event(event: dict) -> tuple[str, bool]:
    event_id = str(event.get("id") or "")
    event_type = str(event.get("type") or "")
    if not event_id or len(event_id) > 120 or not event_type or len(event_type) > 100:
        raise ValueError("billing_event_invalid")
    created = event.get("created")
    event_created_at = _epoch(created)
    if event_created_at is None:
        raise ValueError("billing_event_invalid")
    obj = _object(event)
    safe = _normalized_snapshot(event_type, obj)
    object_id = str(obj.get("id") or "")[:120]

    with database_context(staff=True), transaction.atomic():
        user = _user_for_event(event_type, obj)
        provider_event, was_created = BillingProviderEvent.objects.get_or_create(
            provider=Subscription.PROVIDER_STRIPE,
            event_id=event_id,
            defaults={
                "event_type": event_type,
                "event_created_at": event_created_at,
                "object_id": object_id,
                "user": user,
                "safe_snapshot": safe,
                "status": BillingProviderEvent.STATUS_IGNORED,
            },
        )
        if not was_created:
            return "duplicate", False
        if user is None:
            return BillingProviderEvent.STATUS_IGNORED, True

        if event_type in {
            "customer.subscription.created",
            "customer.subscription.updated",
            "customer.subscription.deleted",
            "invoice.payment_failed",
        }:
            _sub, event_status = _set_subscription(user, event_type, obj, event_created_at)
            provider_event.status = event_status
            provider_event.user = user
            provider_event.save(update_fields=["status", "user"])
        elif event_type in {"checkout.session.completed", "checkout.session.expired"}:
            # Checkout protects the next purchase attempt; subscription events grant access.
            sub = ensure_subscription(user)
            sub = Subscription.objects.select_for_update().get(pk=sub.pk)
            metadata = obj.get("metadata") if isinstance(obj.get("metadata"), dict) else {}
            session_customer = safe["customer_id"]
            canonical = sub.provider_customer_id or sub.stripe_customer_id
            complete = event_type == "checkout.session.completed"
            reservation = CheckoutReservation.objects.filter(subscription=sub).first()
            reservation_id = str(metadata.get("planner_checkout_id") or "")
            if (
                reservation and str(reservation.pk) == reservation_id
                and session_customer == reservation.request_payload["customer"]
                and (not reservation.provider_session_id or reservation.provider_session_id == object_id)
                and (complete or reservation.status != "complete")
            ):
                reservation.status = "complete" if complete else "expired"
                reservation.provider_session_id = object_id
                reservation.provider_subscription_id = safe["subscription_id"]
                reservation.save(update_fields=["status", "provider_session_id", "provider_subscription_id"])
            elif reservation_id or not complete:
                return provider_event.status, True
            elif not reservation and session_customer and safe["subscription_id"] and not sub.provider_subscription_id:
                # A session issued before reservation support can still complete after rollout.
                CheckoutReservation.objects.create(
                    subscription=sub, interval="", request_payload={"customer": session_customer},
                    expires_at=event_created_at, provider_session_id=object_id,
                    provider_subscription_id=safe["subscription_id"], status="complete",
                )
            if complete and session_customer and (not canonical or canonical == session_customer):
                sub.provider = Subscription.PROVIDER_STRIPE
                sub.provider_customer_id = sub.stripe_customer_id = session_customer
                sub.save(update_fields=["provider", "provider_customer_id", "stripe_customer_id"])
            provider_event.status = BillingProviderEvent.STATUS_PROCESSED
            provider_event.save(update_fields=["status"])
        return provider_event.status, True


def decode_stripe_event(raw_body: bytes) -> dict:
    try:
        value = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("billing_event_invalid") from exc
    if not isinstance(value, dict) or not isinstance(value.get("data"), dict):
        raise ValueError("billing_event_invalid")
    return value
