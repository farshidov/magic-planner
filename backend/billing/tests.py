from __future__ import annotations

import hashlib
import hmac
import json
import time
from datetime import timedelta
from unittest.mock import Mock, patch

from workgraph.testing import bind_fixture_owner
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase, override_settings
from django.utils import timezone
from workgraph.testing import FixtureAPIClient, bind_fixture_owner
from rest_framework_simplejwt.tokens import AccessToken

from accounts.models import Profile
from accounts.services import ensure_subscription
from analytics.models import ProductEvent, WorkspaceFeatureFlag
from billing.entitlements import effective_plan, has_entitlement
from billing.models import BillingProviderEvent, CheckoutReservation, Plan, Subscription
from billing.services import billing_overview
from graph.models import Workspace
from jobs.services import database_context
from planning.models import WeeklyReview

User = get_user_model()
PRO_KEY = "strategy_experiments"




class BillingEntitlementTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="bill@example.test", email="bill@example.test", password="Str0ng-Passw0rd!"
        )
        bind_fixture_owner(self.user)
        self.profile = Profile.objects.create(user=self.user, email_verified_at=timezone.now())
        bind_fixture_owner(self.user)
        self.workspace = Workspace.objects.create(owner=self.user, name="Billing test")
        self.free = Plan.objects.get(slug="free")
        self.pro = Plan.objects.get(slug="pro")
        self.sub = ensure_subscription(self.user)
        self.client = FixtureAPIClient()
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {AccessToken.for_user(self.user)}")

    def test_core_loop_and_basic_weekly_review_are_always_free(self):
        self.assertTrue(has_entitlement(self.user, "core_loop"))
        self.assertTrue(has_entitlement(self.user, "basic_weekly_review"))
        self.assertFalse(has_entitlement(self.user, PRO_KEY))

    def test_pro_entitlements_require_valid_trial_or_paid_period(self):
        now = timezone.now()
        self.sub.plan = self.pro
        self.sub.status = Subscription.STATUS_TRIALING
        self.sub.trial_started_at = now - timedelta(days=1)
        self.sub.trial_ends_at = now + timedelta(days=1)
        self.sub.save()
        self.assertTrue(has_entitlement(self.user, PRO_KEY, now=now))
        self.assertEqual(effective_plan(self.user, now=now), self.pro)
        self.assertFalse(has_entitlement(self.user, PRO_KEY, now=now + timedelta(days=2)))
        self.assertEqual(effective_plan(self.user, now=now + timedelta(days=2)), self.free)
        # Expiry changes effective access without deleting or rewriting the stored history.
        self.sub.refresh_from_db()
        self.assertEqual(self.sub.plan_id, self.pro.pk)
        self.assertEqual(self.sub.status, Subscription.STATUS_TRIALING)

    def test_canceled_subscription_keeps_access_only_until_period_end(self):
        now = timezone.now()
        self.sub.plan = self.pro
        self.sub.status = Subscription.STATUS_CANCELED
        self.sub.current_period_end = now + timedelta(hours=2)
        self.sub.save()
        self.assertTrue(has_entitlement(self.user, PRO_KEY, now=now))
        self.assertFalse(has_entitlement(self.user, PRO_KEY, now=now + timedelta(hours=3)))

    def test_past_due_subscription_falls_back_to_free_without_erasing_records(self):
        self.sub.plan = self.pro
        self.sub.status = Subscription.STATUS_PAST_DUE
        self.sub.save()
        self.assertFalse(has_entitlement(self.user, PRO_KEY))
        self.assertEqual(effective_plan(self.user), self.free)
        self.assertEqual(self.sub.plan_id, self.pro.pk)

    @override_settings(BILLING_ENFORCE_ENTITLEMENTS=True)
    def test_workspace_rollout_flag_is_also_bounded_by_entitlement(self):
        WorkspaceFeatureFlag.objects.create(
            workspace=self.workspace, key="strategy_experiments", enabled=True
        )
        from analytics.flags import get_feature_snapshot, is_feature_enabled

        self.assertFalse(is_feature_enabled(self.workspace, "strategy_experiments"))
        self.assertFalse(get_feature_snapshot(self.workspace)["strategy_experiments"])
        self.sub.plan = self.pro
        self.sub.status = Subscription.STATUS_ACTIVE
        self.sub.current_period_end = timezone.now() + timedelta(days=30)
        self.sub.save()
        self.assertTrue(is_feature_enabled(self.workspace, "strategy_experiments"))


@override_settings(BILLING_ENFORCE_ENTITLEMENTS=True, PRO_TRIAL_DAYS=7)
class ContextualTrialTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="trial@example.test", email="trial@example.test", password="Str0ng-Passw0rd!"
        )
        bind_fixture_owner(self.user)
        Profile.objects.create(user=self.user, email_verified_at=timezone.now())
        bind_fixture_owner(self.user)
        self.workspace = Workspace.objects.create(owner=self.user, name="Trial")
        WorkspaceFeatureFlag.objects.create(
            workspace=self.workspace, key="contextual_trial", enabled=True
        )
        self.sub = ensure_subscription(self.user)
        self.client = FixtureAPIClient()
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {AccessToken.for_user(self.user)}")

    def _activation_and_need(self):
        now = timezone.now()
        ProductEvent.objects.create(
            user=self.user,
            workspace=self.workspace,
            event_name="activation_achieved",
            occurred_at=now - timedelta(days=1),
        )
        WeeklyReview.objects.create(
            workspace=self.workspace,
            week_start=timezone.localdate() - timedelta(days=timezone.localdate().weekday()),
            timezone_name="Asia/Tehran",
            status=WeeklyReview.STATUS_COMPLETED,
            reviewed_at=now,
        )

    def test_offer_requires_activation_meaningful_need_and_feature_gate(self):
        self.assertFalse(billing_overview(self.user, self.workspace)["trial_offer"]["eligible"])
        self._activation_and_need()
        self.assertTrue(billing_overview(self.user, self.workspace)["trial_offer"]["eligible"])
        WorkspaceFeatureFlag.objects.filter(workspace=self.workspace, key="contextual_trial").update(enabled=False)
        self.assertFalse(billing_overview(self.user, self.workspace)["trial_offer"]["eligible"])

    def test_get_does_not_start_trial_and_explicit_start_is_idempotent(self):
        self._activation_and_need()
        before = self.client.get("/api/billing/")
        self.assertTrue(before.data["trial_offer"]["eligible"])
        self.sub.refresh_from_db()
        self.assertIsNone(self.sub.trial_started_at)
        response = self.client.post("/api/billing/trial/start/", {}, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        first_end = response.data["trial_ends_at"]
        replay = self.client.post("/api/billing/trial/start/", {}, format="json")
        self.assertEqual(replay.status_code, 200, replay.data)
        self.assertTrue(replay.data["already_started"])
        self.assertEqual(replay.data["trial_ends_at"], first_end)
        self.assertTrue(has_entitlement(self.user, PRO_KEY))

    def test_expired_or_previously_used_trial_cannot_restart(self):
        self._activation_and_need()
        self.sub.trial_started_at = timezone.now() - timedelta(days=9)
        self.sub.trial_ends_at = timezone.now() - timedelta(days=2)
        self.sub.status = Subscription.STATUS_EXPIRED
        self.sub.plan = Plan.objects.get(slug="pro")
        self.sub.save()
        response = self.client.post("/api/billing/trial/start/", {}, format="json")
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data["code"], "trial_already_used")


@override_settings(BILLING_LIVE_ENABLED=True, BILLING_ENFORCE_ENTITLEMENTS=True, BILLING_STRIPE_SECRET_KEY="sk_test_unit", BILLING_STRIPE_WEBHOOK_SECRET="whsec_unit", PUBLIC_BASE_URL="https://planner.example.test")
class StripeBillingTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="stripe@example.test", email="stripe@example.test", password="Str0ng-Passw0rd!"
        )
        bind_fixture_owner(self.user)
        Profile.objects.create(user=self.user, email_verified_at=timezone.now())
        bind_fixture_owner(self.user)
        self.workspace = Workspace.objects.create(owner=self.user, name="Stripe")
        self.sub = ensure_subscription(self.user)
        self.pro = Plan.objects.get(slug="pro")
        self.client = FixtureAPIClient()
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {AccessToken.for_user(self.user)}")

    @staticmethod
    def _event(event_id, event_type, obj, *, created=None):
        return {
            "id": event_id,
            "type": event_type,
            "created": int(time.time()) if created is None else created,
            "data": {"object": obj},
        }

    @staticmethod
    def _signed_post(client, event):
        body = json.dumps(event, separators=(",", ":")).encode()
        timestamp = int(time.time())
        signed = str(timestamp).encode() + b"." + body
        digest = hmac.new(b"whsec_unit", signed, hashlib.sha256).hexdigest()
        return client.generic(
            "POST", "/api/billing/stripe/webhook/", data=body,
            content_type="application/json",
            HTTP_STRIPE_SIGNATURE=f"t={timestamp},v1={digest}",
        )

    def test_checkout_is_closed_until_price_and_commercial_eligibility_are_set(self):
        response = self.client.post(
            "/api/billing/checkout/",
            {"interval": "monthly", "idempotency_key": "unit-test-key"},
            format="json",
        )
        self.assertEqual(response.status_code, 409)
        self.assertEqual(self.sub.plan_id, Plan.objects.get(slug="free").pk)

    def _enable_checkout(self):
        self.pro.commercially_eligible = True
        self.pro.currency = "USD"
        self.pro.monthly_price_minor = 1200
        self.pro.stripe_price_id = "price_monthly"
        self.pro.annual_price_minor = 12000
        self.pro.stripe_annual_price_id = "price_annual"
        self.pro.save()

    def _checkout(self, interval="monthly", key="unit-test-key"):
        return self.client.post(
            "/api/billing/checkout/", {"interval": interval, "idempotency_key": key}, format="json",
        )

    @staticmethod
    def _provider_reply(**payload):
        response = Mock(status_code=200)
        response.json.return_value = payload
        return response

    def test_configured_checkout_reuses_customer_and_pending_session_across_intervals(self):
        self._enable_checkout()
        reply = self._provider_reply(
            url="https://checkout.stripe.com/c/pay/cs_test", id="cs_test", status="open", customer="cus_test",
        )
        with (
            patch("billing.stripe_provider.requests.post", side_effect=[self._provider_reply(id="cus_test"), reply]) as post,
            patch("billing.stripe_provider.requests.get", return_value=reply) as get,
        ):
            response = self._checkout()
            repeat = self._checkout("annual", "different-key")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(repeat.data, response.data)
        reservation = CheckoutReservation.objects.get(subscription=self.sub)
        self.assertEqual(response.data["url"], "https://checkout.stripe.com/c/pay/cs_test")
        self.assertEqual(reservation.interval, "monthly")
        self.assertEqual(post.call_args.kwargs["headers"]["Idempotency-Key"], f"planner-checkout-{reservation.pk}")
        self.assertEqual(post.call_args.kwargs["data"]["customer"], "cus_test")
        self.assertEqual(post.call_count, 2)
        self.assertTrue(get.call_args.args[0].endswith("/checkout/sessions/cs_test"))
        self.sub.refresh_from_db()
        self.assertEqual(self.sub.provider_customer_id, "cus_test")
        self.assertEqual(self.sub.plan.slug, "free")

    def test_paid_or_past_due_subscription_routes_to_portal(self):
        self.sub.provider = Subscription.PROVIDER_STRIPE
        self.sub.provider_customer_id = "cus_paid"
        self.sub.provider_subscription_id = "sub_paid"
        self.sub.status = Subscription.STATUS_PAST_DUE
        self.sub.save()
        with patch("billing.stripe_provider.requests.post", return_value=self._provider_reply(
            url="https://billing.stripe.com/p/session",
        )) as post:
            response = self._checkout("annual")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["kind"], "portal")
        self.assertTrue(post.call_args.args[0].endswith("/billing_portal/sessions"))
        self.assertEqual(post.call_args.kwargs["data"]["customer"], "cus_paid")
        self.assertFalse(CheckoutReservation.objects.exists())
        overview = self.client.get("/api/billing/")
        self.assertTrue(overview.data["checkout"]["blocked_by_subscription"])
        self.assertTrue(overview.data["portal_available"])

    def test_lost_checkout_response_recovers_with_the_same_provider_idempotency_key(self):
        from requests import Timeout

        self._enable_checkout()
        self.sub.provider_customer_id = "cus_test"
        self.sub.save()
        with (
            patch("billing.stripe_provider.requests.post", side_effect=Timeout()) as post,
            patch("billing.stripe_provider.requests.get", return_value=self._provider_reply(data=[], has_more=False)),
        ):
            first = self._checkout()
        self.assertEqual(first.status_code, 503)
        self.assertEqual(CheckoutReservation.objects.get().status, "pending")
        replay = self._provider_reply(
            url="https://checkout.stripe.com/c/pay/cs_test", id="cs_test", status="open", customer="cus_test",
        )
        with patch("billing.stripe_provider.requests.post", return_value=replay) as retry_post:
            response = self._checkout("annual", "other-key")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(post.call_args.kwargs, retry_post.call_args.kwargs)

    def test_matching_expiration_releases_only_that_reservation(self):
        self._enable_checkout()
        self.sub.provider_customer_id = "cus_test"
        self.sub.save()
        first = self._provider_reply(
            url="https://checkout.stripe.com/c/pay/cs_first", id="cs_first", status="open", customer="cus_test",
        )
        second = self._provider_reply(
            url="https://checkout.stripe.com/c/pay/cs_second", id="cs_second", status="open", customer="cus_test",
        )
        with patch("billing.stripe_provider.requests.post", side_effect=[first, second]):
            self.assertEqual(self._checkout().status_code, 200)
            reservation = CheckoutReservation.objects.get()
            event = self._event("evt_expired", "checkout.session.expired", {
                "id": "cs_first", "customer": "cus_test",
                "metadata": {"planner_checkout_id": str(reservation.pk), "user_id": str(self.user.pk)},
            })
            self.assertEqual(self._signed_post(self.client, event).status_code, 200)
            self.assertEqual(self._checkout("annual", "other-key").status_code, 200)
            replacement = CheckoutReservation.objects.get()
            self.assertNotEqual(replacement.pk, reservation.pk)
            self.assertEqual(replacement.interval, "annual")
            stale = {**event, "id": "evt_stale_expiration"}
            self._signed_post(self.client, stale)
            replacement.refresh_from_db()
            self.assertEqual(replacement.status, "pending")

    def test_checkout_completed_before_subscription_webhook_routes_to_portal(self):
        self._enable_checkout()
        self.sub.provider_customer_id = "cus_test"
        self.sub.save()
        first = self._provider_reply(
            url="https://checkout.stripe.com/c/pay/cs_first", id="cs_first", status="open", customer="cus_test",
        )
        with patch("billing.stripe_provider.requests.post", return_value=first):
            self.assertEqual(self._checkout().status_code, 200)
        complete = self._provider_reply(id="cs_first", status="complete", customer="cus_test", subscription="sub_new")
        with (
            patch("billing.stripe_provider.requests.get", side_effect=[complete, self._provider_reply(status="incomplete")]),
            patch("billing.stripe_provider.requests.post", return_value=self._provider_reply(
                url="https://billing.stripe.com/p/session",
            )) as post,
        ):
            response = self._checkout("annual", "other-key")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["kind"], "portal")
        self.assertTrue(post.call_args.args[0].endswith("/billing_portal/sessions"))
        self.assertEqual(CheckoutReservation.objects.get().status, "complete")
        self.sub.refresh_from_db()
        self.assertEqual(self.sub.plan.slug, "free")

    def test_invalid_signature_is_rejected(self):
        response = self.client.generic(
            "POST", "/api/billing/stripe/webhook/", data=b"{}",
            content_type="application/json", HTTP_STRIPE_SIGNATURE="t=1,v1=nope",
        )
        self.assertEqual(response.status_code, 400)

    def test_checkout_completed_records_safe_event_without_granting_pro(self):
        event = self._event("evt_checkout", "checkout.session.completed", {
            "id": "cs_test_1",
            "client_reference_id": str(self.user.pk),
            "customer": "cus_safe",
            "subscription": "sub_wait_for_webhook",
            "metadata": {"user_id": str(self.user.pk)},
            "customer_details": {"email": "private@example.test"},
        })
        response = self._signed_post(self.client, event)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["outcome"], "processed")
        self.sub.refresh_from_db()
        self.assertEqual(self.sub.plan.slug, "free")
        self.assertFalse(has_entitlement(self.user, PRO_KEY))
        with database_context(staff=True):
            row = BillingProviderEvent.objects.get(event_id="evt_checkout")
            self.assertEqual(row.safe_snapshot["customer_id"], "cus_safe")
            self.assertNotIn("customer_details", row.safe_snapshot)
            self.assertNotIn("private@example.test", json.dumps(row.safe_snapshot))

    def test_subscription_webhook_grants_and_deduplicates_and_old_event_cannot_revert(self):
        now = int(time.time())
        active = self._event("evt_active", "customer.subscription.updated", {
            "id": "sub_1", "customer": "cus_1", "status": "active",
            "current_period_start": now - 10, "current_period_end": now + 3600,
            "cancel_at_period_end": False, "metadata": {"user_id": str(self.user.pk)},
        }, created=now)
        response = self._signed_post(self.client, active)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(has_entitlement(self.user, PRO_KEY))
        duplicate = self._signed_post(self.client, active)
        self.assertEqual(duplicate.data["outcome"], "duplicate")
        stale = self._event("evt_old", "customer.subscription.deleted", {
            "id": "sub_1", "customer": "cus_1", "status": "canceled",
            "current_period_end": now - 100, "metadata": {"user_id": str(self.user.pk)},
        }, created=now - 20)
        late = self._signed_post(self.client, stale)
        self.assertEqual(late.data["outcome"], BillingProviderEvent.STATUS_OUT_OF_ORDER)
        self.assertTrue(has_entitlement(self.user, PRO_KEY))

    def test_payment_failure_downgrades_access_but_preserves_history(self):
        self.sub.plan = self.pro
        self.sub.status = Subscription.STATUS_ACTIVE
        self.sub.provider = Subscription.PROVIDER_STRIPE
        self.sub.provider_subscription_id = "sub_pay"
        self.sub.save()
        event = self._event("evt_failed", "invoice.payment_failed", {
            "id": "in_1", "customer": "cus_1", "subscription": "sub_pay",
        })
        response = self._signed_post(self.client, event)
        self.assertEqual(response.status_code, 200, response.data)
        self.sub.refresh_from_db()
        self.assertEqual(self.sub.status, Subscription.STATUS_PAST_DUE)
        self.assertFalse(has_entitlement(self.user, PRO_KEY))
        self.assertEqual(self.sub.plan_id, self.pro.pk)

    def test_billing_provider_event_table_uses_forced_tenant_rls(self):
        if connection.vendor != "postgresql":
            self.skipTest("FORCE RLS is PostgreSQL-only")
        with connection.cursor() as cursor:
            cursor.execute("SELECT relrowsecurity, relforcerowsecurity FROM pg_class WHERE oid = 'billing_billingproviderevent'::regclass")
            self.assertEqual(cursor.fetchone(), (True, True))
        other = User.objects.create_user(username="other-billing@example.test", email="other-billing@example.test")
        with database_context(staff=True):
            BillingProviderEvent.objects.create(provider="stripe", event_id="evt_mine", event_type="noop", user=self.user)
            BillingProviderEvent.objects.create(provider="stripe", event_id="evt_other", event_type="noop", user=other)
        with connection.cursor() as cursor:
            cursor.execute("SELECT set_config('app.user_id', %s, false)", [str(self.user.pk)])
            cursor.execute("SELECT set_config('app.is_staff', '0', false)")
        self.assertEqual(list(BillingProviderEvent.objects.values_list("event_id", flat=True)), ["evt_mine"])


class LivePerMinutePricingTests(TestCase):
    def test_live_is_priced_per_minute_with_a_cheaper_standby_rate(self):
        from billing.ai_pricing import calculate_cost_microusd

        # 4 active minutes at $0.05 + 2 standby minutes at $0.02 = $0.24
        self.assertEqual(calculate_cost_microusd("gpt-live-1.1", {"duration_seconds": 360, "standby_seconds": 120}), 240_000)
        # all active: 1 minute = $0.05
        self.assertEqual(calculate_cost_microusd("gpt-live-1.1", {"duration_seconds": 60}), 50_000)
        # standby can never exceed the session length
        self.assertEqual(calculate_cost_microusd("gpt-live-1.1", {"duration_seconds": 60, "standby_seconds": 600}), 20_000)

    def test_ending_a_live_session_uses_the_relayed_standby_seconds(self):
        from datetime import timedelta

        from django.contrib.auth import get_user_model

        from billing.ai_usage import finish_realtime_usage, start_realtime_usage
        from graph.models import Workspace

        user = get_user_model().objects.create_user(username="live-price", email="live-price@example.test")
        bind_fixture_owner(user)
        ws = Workspace.objects.create(owner=user)
        # Keep the start on its original aggregate day, even just after midnight.
        started = start_realtime_usage(user=user, workspace=ws, model="gpt-live-1.1", session_id="live-standby")
        event = finish_realtime_usage("live-standby", ended_at=started.created_at + timedelta(minutes=6),
                                      terminal_usage={"active_seconds": 240, "paused_seconds": 120})
        self.assertAlmostEqual(event.cost_microusd, 240_000, delta=1_000)
        self.assertEqual(event.metadata["standby_seconds"], "120")
