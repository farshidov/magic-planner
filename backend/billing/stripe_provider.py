from __future__ import annotations

from urllib.parse import quote

import requests
from django.conf import settings


class BillingProviderError(Exception):
    def __init__(self, code: str, status_code: int = 503):
        self.code = code
        self.status_code = status_code
        super().__init__(code)


STRIPE_API = "https://api.stripe.com/v1"


def _request(path: str, form: dict | None = None, *, idempotency_key: str = "", params: dict | None = None) -> dict:
    if not settings.BILLING_LIVE_ENABLED or not settings.BILLING_ENFORCE_ENTITLEMENTS or not settings.BILLING_STRIPE_SECRET_KEY or not settings.BILLING_STRIPE_WEBHOOK_SECRET:
        raise BillingProviderError("billing_unavailable")
    headers = {"Authorization": f"Bearer {settings.BILLING_STRIPE_SECRET_KEY}"}
    if idempotency_key:
        headers["Idempotency-Key"] = idempotency_key
    try:
        if form is None:
            response = requests.get(f"{STRIPE_API}{path}", params=params, headers=headers, timeout=10)
        else:
            response = requests.post(f"{STRIPE_API}{path}", data=form, headers=headers, timeout=10)
    except requests.RequestException as exc:
        raise BillingProviderError("billing_provider_unavailable") from exc
    if response.status_code >= 400:
        # Keep provider body, identifiers and secrets out of client responses and logs.
        raise BillingProviderError("billing_provider_rejected", 502)
    try:
        data = response.json()
    except ValueError as exc:
        raise BillingProviderError("billing_provider_invalid_response", 502) from exc
    if not isinstance(data, dict):
        raise BillingProviderError("billing_provider_invalid_response", 502)
    return data


def checkout_payload(*, user, plan, interval, reservation_id, customer_id, expires_at) -> dict:
    price_id = plan.stripe_price_id if interval == "monthly" else plan.stripe_annual_price_id
    amount = plan.monthly_price_minor if interval == "monthly" else plan.annual_price_minor
    if not (plan.commercially_eligible and plan.currency and price_id and amount is not None):
        raise BillingProviderError("billing_price_unavailable", 409)
    base = settings.PUBLIC_BASE_URL.rstrip("/")
    if not base.startswith("https://"):
        raise BillingProviderError("billing_return_url_invalid", 409)
    return {
        "mode": "subscription",
        "customer": customer_id,
        "line_items[0][price]": price_id,
        "line_items[0][quantity]": "1",
        "client_reference_id": str(user.pk),
        "metadata[user_id]": str(user.pk),
        "metadata[planner_checkout_id]": str(reservation_id),
        "subscription_data[metadata][user_id]": str(user.pk),
        "expires_at": int(expires_at.timestamp()),
        "success_url": f"{base}/?billing=return",
        "cancel_url": f"{base}/?billing=cancel",
    }


def create_customer(subscription) -> str:
    data = _request(
        "/customers",
        {"metadata[user_id]": str(subscription.user_id)},
        idempotency_key=f"planner-customer-{subscription.pk}",
    )
    identifier = data.get("id")
    if not isinstance(identifier, str) or not identifier.startswith("cus_") or len(identifier) > 120:
        raise BillingProviderError("billing_provider_invalid_response", 502)
    return identifier


def create_checkout_session(reservation) -> dict:
    return _request(
        "/checkout/sessions", reservation.request_payload,
        idempotency_key=f"planner-checkout-{reservation.pk}",
    )


def retrieve_checkout_session(session_id: str) -> dict:
    return _request(f"/checkout/sessions/{quote(session_id, safe='')}")


def retrieve_subscription(subscription_id: str) -> dict:
    return _request(f"/subscriptions/{quote(subscription_id, safe='')}")


def find_checkout_session(reservation) -> dict | None:
    params = {
        "customer": reservation.request_payload["customer"],
        "created[gte]": int(reservation.created_at.timestamp()) - 60,
        "limit": 100,
    }
    for _ in range(10):
        data = _request("/checkout/sessions", params=params)
        entries = data.get("data")
        if not isinstance(entries, list) or not isinstance(data.get("has_more"), bool):
            break
        for session in entries:
            if isinstance(session, dict) and (session.get("metadata") or {}).get("planner_checkout_id") == str(reservation.pk):
                return session
        if not data["has_more"]:
            return None
        if not entries or not isinstance(entries[-1], dict) or not entries[-1].get("id"):
            break
        params["starting_after"] = entries[-1]["id"]
    raise BillingProviderError("billing_provider_invalid_response", 502)


def create_portal_session(*, customer_id: str) -> str:
    if not customer_id:
        raise BillingProviderError("billing_portal_unavailable", 409)
    base = settings.PUBLIC_BASE_URL.rstrip("/")
    if not base.startswith("https://"):
        raise BillingProviderError("billing_return_url_invalid", 409)
    data = _request(
        "/billing_portal/sessions",
        {"customer": customer_id, "return_url": f"{base}/?billing=portal"},
    )
    url = data.get("url")
    if not isinstance(url, str) or not url.startswith("https://billing.stripe.com/"):
        raise BillingProviderError("billing_provider_invalid_response", 502)
    return url
