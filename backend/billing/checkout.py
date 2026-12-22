from __future__ import annotations

import uuid
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from .models import CheckoutReservation, Plan, Subscription
from .stripe_provider import (
    BillingProviderError,
    checkout_payload,
    create_checkout_session,
    create_customer,
    create_portal_session,
    find_checkout_session,
    retrieve_checkout_session,
    retrieve_subscription,
)

_TERMINAL_SUBSCRIPTIONS = {"canceled", "incomplete_expired"}


def _customer_id(subscription):
    return subscription.provider_customer_id or subscription.stripe_customer_id


def has_current_stripe_subscription(subscription) -> bool:
    return bool(subscription.provider_subscription_id and (
        subscription.status != Subscription.STATUS_EXPIRED
        or (subscription.current_period_end and subscription.current_period_end > timezone.now())
    ))


def _canonical_customer(subscription):
    current = _customer_id(subscription)
    if current:
        return current
    customer = create_customer(subscription)
    with transaction.atomic():
        current = Subscription.objects.select_for_update().get(pk=subscription.pk)
        if _customer_id(current):
            return _customer_id(current)
        current.provider_customer_id = current.stripe_customer_id = customer
        current.save(update_fields=["provider_customer_id", "stripe_customer_id"])
    return customer


def _reserve(subscription, user, interval, customer_id, previous_id=None):
    with transaction.atomic():
        current = Subscription.objects.select_for_update().get(pk=subscription.pk)
        if has_current_stripe_subscription(current):
            return None
        customer_id = _customer_id(current) or customer_id
        existing = CheckoutReservation.objects.filter(subscription=current).first()
        if existing and existing.pk != previous_id:
            return existing
        if existing:
            existing.delete()
        plan = Plan.objects.filter(slug="pro", is_active=True).first()
        if plan is None:
            raise BillingProviderError("billing_price_unavailable", 409)
        reservation_id = uuid.uuid4()
        expires_at = timezone.now() + timedelta(hours=2)
        return CheckoutReservation.objects.create(
            pk=reservation_id, subscription=current, interval=interval, expires_at=expires_at,
            request_payload=checkout_payload(
                user=user, plan=plan, interval=interval, reservation_id=reservation_id,
                customer_id=customer_id, expires_at=expires_at,
            ),
        )


def _provider_session(reservation):
    if reservation.provider_session_id:
        return retrieve_checkout_session(reservation.provider_session_id)
    # Stripe requires at least 30 minutes remaining when creating a Checkout Session.
    if timezone.now() < reservation.expires_at - timedelta(minutes=31):
        try:
            return create_checkout_session(reservation)
        except BillingProviderError:
            session = find_checkout_session(reservation)
            if session:
                return session
            raise
    session = find_checkout_session(reservation)
    if session is None and timezone.now() <= reservation.expires_at + timedelta(minutes=1):
        raise BillingProviderError("billing_checkout_pending", 409)
    return session


def _identifier(value, prefix):
    return value if isinstance(value, str) and value.startswith(prefix) and len(value) <= 120 else ""


def _read_receipt(reservation, session):
    status = session.get("status")
    session_id = _identifier(session.get("id"), "cs_")
    subscription_id = _identifier(session.get("subscription"), "sub_")
    if (
        not session_id or status not in {"open", "complete", "expired"}
        or session.get("customer") != reservation.request_payload["customer"]
    ):
        raise BillingProviderError("billing_provider_invalid_response", 502)
    updates = {"provider_session_id": session_id}
    if status in {"complete", "expired"}:
        updates["status"] = status
    if subscription_id:
        updates["provider_subscription_id"] = subscription_id
    CheckoutReservation.objects.filter(pk=reservation.pk).exclude(status="complete").update(**updates)
    return status, subscription_id


def begin_checkout(user, subscription, interval, *, available):
    customer_id = _customer_id(subscription)
    if has_current_stripe_subscription(subscription):
        return create_portal_session(customer_id=customer_id), "portal"
    if not available:
        raise BillingProviderError("billing_unavailable", 409)
    if subscription.provider_subscription_id:
        provider_sub = retrieve_subscription(subscription.provider_subscription_id)
        if provider_sub.get("status") not in _TERMINAL_SUBSCRIPTIONS:
            return create_portal_session(customer_id=customer_id), "portal"

    customer_id = _canonical_customer(subscription)
    reservation = _reserve(subscription, user, interval, customer_id)
    for _ in range(3):
        if reservation is None:
            subscription.refresh_from_db()
            return create_portal_session(customer_id=_customer_id(subscription)), "portal"
        if reservation.status == "complete":
            provider_id = reservation.provider_subscription_id
            if not provider_id or retrieve_subscription(provider_id).get("status") not in _TERMINAL_SUBSCRIPTIONS:
                return create_portal_session(customer_id=reservation.request_payload["customer"]), "portal"
        elif reservation.status != "expired":
            session = _provider_session(reservation)
            if session is not None:
                status, provider_id = _read_receipt(reservation, session)
                if status == "open":
                    url = session.get("url")
                    if not isinstance(url, str) or not url.startswith("https://checkout.stripe.com/"):
                        raise BillingProviderError("billing_provider_invalid_response", 502)
                    return url, "checkout"
                if status == "complete":
                    if not provider_id or retrieve_subscription(provider_id).get("status") not in _TERMINAL_SUBSCRIPTIONS:
                        return create_portal_session(customer_id=reservation.request_payload["customer"]), "portal"
        reservation = _reserve(subscription, user, interval, customer_id, previous_id=reservation.pk)
    raise BillingProviderError("billing_checkout_pending", 409)
