from datetime import datetime, time
from unittest.mock import patch
from zoneinfo import ZoneInfo

from workgraph.testing import FixtureAPIClient, bind_fixture_owner
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework_simplejwt.tokens import RefreshToken

from accounts.models import Profile
from analytics.models import ProductEvent, WorkspaceFeatureFlag
from graph.models import Workspace

from .models import ReleasePushDelivery, WebPushSubscription
from .services import (
    materialize_release_push_deliveries,
    schedule_release_pushes,
)

User = get_user_model()


@override_settings(
    WORKGRAPH_RELEASE_VERSION="0.8.1",
    WEB_PUSH_VAPID_PUBLIC_KEY="test-public",
    WEB_PUSH_VAPID_PRIVATE_KEY="test-private",
    WEB_PUSH_VAPID_SUBJECT="mailto:push@example.test",
)
class ReleasePushTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="release@example.test", email="release@example.test")
        self.profile = Profile.objects.create(user=self.user, email_verified_at=timezone.now())
        bind_fixture_owner(self.user)
        self.workspace = Workspace.objects.create(owner=self.user)
        self.client = FixtureAPIClient()
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {RefreshToken.for_user(self.user).access_token}")

    def enable(self, *keys):
        for key in keys:
            WorkspaceFeatureFlag.objects.update_or_create(
                workspace=self.workspace, key=key, defaults={"enabled": True}
            )

    def subscription(self, user=None, device_id=None):
        user = user or self.user
        device_id = device_id or __import__("uuid").uuid4()
        endpoint = f"https://fcm.googleapis.com/fcm/send/{device_id}"
        return WebPushSubscription.objects.create(
            user=user,
            device_id=device_id,
            endpoint=endpoint,
            endpoint_hash=__import__("hashlib").sha256(endpoint.encode()).hexdigest(),
            p256dh="p256dh",
            auth="auth",
            browser="chrome",
            platform="android",
        )

    @patch("push_notifications.services.vapid_configuration_ready", return_value=True)
    def test_release_is_one_per_device_and_skips_device_already_on_release(self, _ready):
        self.enable("web_push", "release_push")
        subscription = self.subscription()
        tick = datetime(2026, 11, 16, 12, tzinfo=ZoneInfo("Asia/Tehran"))

        self.assertEqual(materialize_release_push_deliveries(tick), 1)
        self.assertEqual(materialize_release_push_deliveries(tick), 0)
        delivery = ReleasePushDelivery.objects.get(subscription=subscription)
        self.assertEqual(delivery.release_version, "0.8.1")
        self.assertEqual(delivery.status, ReleasePushDelivery.STATUS_SCHEDULED)

        subscription.last_seen_app_version = "0.8.1"
        subscription.save(update_fields=["last_seen_app_version"])
        self.assertEqual(materialize_release_push_deliveries(tick), 0)
        delivery.refresh_from_db()
        self.assertEqual(delivery.status, ReleasePushDelivery.STATUS_SKIPPED)
        self.assertEqual(delivery.error_code, "already_current")

    @patch("push_notifications.services.vapid_configuration_ready", return_value=True)
    def test_release_dispatch_ignores_daily_preferences_and_quiet_hours(self, _ready):
        self.enable("web_push", "release_push")
        self.profile.daily_push_enabled = False
        self.profile.quiet_start = time(0)
        self.profile.quiet_end = time(0)
        self.profile.save(update_fields=["daily_push_enabled", "quiet_start", "quiet_end"])
        subscription = self.subscription()
        tick = datetime(2026, 11, 16, 23, tzinfo=ZoneInfo("Asia/Tehran"))

        with patch("push_notifications.services._send_subscription", return_value=(True, None)) as send:
            self.assertEqual(schedule_release_pushes(tick), 1)
            self.assertEqual(schedule_release_pushes(tick), 0)

        delivery = ReleasePushDelivery.objects.get(subscription=subscription)
        self.assertEqual(delivery.status, ReleasePushDelivery.STATUS_SENT)
        message = send.call_args.args[1]
        self.assertEqual(message["delivery_kind"], "release_update")
        self.assertEqual(message["release_version"], "0.8.1")
        self.assertIn("wg_update=1", message["url"])

    @patch("push_notifications.services.vapid_configuration_ready", return_value=True)
    def test_unknown_provider_outcome_is_terminal(self, _ready):
        self.enable("web_push", "release_push")
        subscription = self.subscription()
        tick = datetime(2026, 11, 16, 12, tzinfo=ZoneInfo("Asia/Tehran"))

        with patch("push_notifications.services._send_subscription", return_value=(False, None)) as send:
            self.assertEqual(schedule_release_pushes(tick), 0)
            self.assertEqual(schedule_release_pushes(tick), 0)
        delivery = ReleasePushDelivery.objects.get(subscription=subscription)
        self.assertEqual(delivery.status, ReleasePushDelivery.STATUS_UNKNOWN)
        self.assertEqual(send.call_count, 1)

    @patch("push_notifications.services.vapid_configuration_ready", return_value=True)
    def test_expired_provider_endpoint_is_disabled(self, _ready):
        self.enable("web_push", "release_push")
        subscription = self.subscription()
        tick = datetime(2026, 11, 16, 12, tzinfo=ZoneInfo("Asia/Tehran"))

        with patch("push_notifications.services._send_subscription", return_value=(False, 410)):
            schedule_release_pushes(tick)

        delivery = ReleasePushDelivery.objects.get(subscription=subscription)
        subscription.refresh_from_db()
        self.assertEqual(delivery.status, ReleasePushDelivery.STATUS_FAILED)
        self.assertEqual(delivery.error_code, "subscription_expired")
        self.assertFalse(subscription.enabled)

    @patch("push_notifications.services.vapid_configuration_ready", return_value=True)
    def test_new_release_supersedes_older_pending_release(self, _ready):
        self.enable("web_push", "release_push")
        subscription = self.subscription()
        tick = datetime(2026, 11, 16, 12, tzinfo=ZoneInfo("Asia/Tehran"))
        self.assertEqual(materialize_release_push_deliveries(tick), 1)

        with override_settings(WORKGRAPH_RELEASE_VERSION="0.8.2"):
            self.assertEqual(materialize_release_push_deliveries(tick), 1)

        old = ReleasePushDelivery.objects.get(subscription=subscription, release_version="0.8.1")
        current = ReleasePushDelivery.objects.get(subscription=subscription, release_version="0.8.2")
        self.assertEqual(old.status, ReleasePushDelivery.STATUS_SKIPPED)
        self.assertEqual(old.error_code, "superseded")
        self.assertEqual(current.status, ReleasePushDelivery.STATUS_SCHEDULED)

    @patch("push_notifications.services.vapid_configuration_ready", return_value=True)
    def test_invalid_or_missing_release_version_does_not_materialize(self, _ready):
        self.enable("web_push", "release_push")
        self.subscription()
        tick = datetime(2026, 11, 16, 12, tzinfo=ZoneInfo("Asia/Tehran"))
        with override_settings(WORKGRAPH_RELEASE_VERSION=""):
            self.assertEqual(materialize_release_push_deliveries(tick), 0)
        with override_settings(WORKGRAPH_RELEASE_VERSION="not a version"):
            self.assertEqual(materialize_release_push_deliveries(tick), 0)
        self.assertFalse(ReleasePushDelivery.objects.exists())

    def test_release_click_requires_owned_delivery_and_stores_only_safe_metadata(self):
        subscription = self.subscription()
        delivery = ReleasePushDelivery.objects.create(
            workspace=self.workspace,
            subscription=subscription,
            release_version="0.8.1",
            planned_for=timezone.now(),
        )
        response = self.client.post(
            "/api/push/events/",
            {
                "event": "click",
                "delivery_id": str(delivery.pk),
                "delivery_kind": "release_update",
                "release_version": "0.8.1",
                "url": "https://secret.example/not-for-storage",
                "body": "متن اعلان نباید ذخیره شود",
            },
            format="json",
        )
        self.assertEqual(response.status_code, 202, response.data)
        event = ProductEvent.objects.get(event_name="push_opened")
        self.assertEqual(event.properties, {"delivery_kind": "release_update", "release_version": "0.8.1"})

        other = User.objects.create_user(username="other-release@example.test", email="other-release@example.test")
        Profile.objects.create(user=other, email_verified_at=timezone.now())
        other_client = FixtureAPIClient()
        other_client.credentials(HTTP_AUTHORIZATION=f"Bearer {RefreshToken.for_user(other).access_token}")
        response = other_client.post(
            "/api/push/events/",
            {
                "event": "click",
                "delivery_id": str(delivery.pk),
                "delivery_kind": "release_update",
                "release_version": "0.8.1",
            },
            format="json",
        )
        self.assertEqual(response.status_code, 404, response.data)

    @patch("push_notifications.views.vapid_configuration_ready", return_value=True)
    def test_subscription_status_records_the_current_bundle_version(self, _ready):
        self.enable("web_push")
        subscription = self.subscription()
        response = self.client.get(
            f"/api/push/subscription/?device_id={subscription.device_id}",
            HTTP_X_APP_VERSION="0.8.1",
        )
        self.assertEqual(response.status_code, 200, response.data)
        subscription.refresh_from_db()
        self.assertEqual(subscription.last_seen_app_version, "0.8.1")
        self.assertIsNotNone(subscription.last_seen_at)
