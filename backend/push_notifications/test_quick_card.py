import base64
import hashlib
import uuid
from datetime import datetime, time, timedelta, timezone as dt_timezone
from unittest.mock import patch

from workgraph.testing import FixtureAPIClient, bind_fixture_owner
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone
from rest_framework_simplejwt.tokens import RefreshToken

from accounts.models import Profile
from analytics.models import WorkspaceFeatureFlag
from graph.models import WorkItem, Workspace

from .actions import make_action_token
from .models import ItemPushDelivery, WebPushSubscription
from .services import _dispatch_item_delivery

User = get_user_model()
UTC = dt_timezone.utc


class _Base(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(username="quickcard@example.test", email="quickcard@example.test")
        self.profile = Profile.objects.create(
            user=self.user, email_verified_at=timezone.now(), daily_push_enabled=True, timezone="UTC",
            quiet_start=time(22, 0), quiet_end=time(8, 0),
        )
        bind_fixture_owner(self.user)
        self.workspace = Workspace.objects.create(owner=self.user)
        for key in ("web_push", "scheduled_item_push"):
            WorkspaceFeatureFlag.objects.update_or_create(workspace=self.workspace, key=key, defaults={"enabled": True})
        self.day = timezone.now().astimezone(UTC).date()
        self.phone = self.subscription()

    def at(self, hour, minute=0):
        return datetime.combine(self.day, time(hour, minute), tzinfo=UTC)

    def subscription(self):
        device_id = uuid.uuid4()
        endpoint = f"https://fcm.googleapis.com/fcm/send/{device_id}"
        return WebPushSubscription.objects.create(
            user=self.user, device_id=device_id, endpoint=endpoint,
            endpoint_hash=hashlib.sha256(endpoint.encode()).hexdigest(),
            p256dh="p256dh", auth="auth", browser="chrome", platform="android",
        )

    def task(self, title, *, urgency=1, importance=1, **extra):
        extra.setdefault("due_on", self.day)
        return WorkItem.objects.create(
            workspace=self.workspace, title=title, okr_level=WorkItem.OKR_TASK,
            status=WorkItem.STATUS_IN_PROGRESS, urgency=urgency, importance=importance, **extra,
        )


class QuickCardPreviewTests(_Base):
    def delivery(self, item, kind=ItemPushDelivery.EVENT_DUE_FALLBACK):
        return ItemPushDelivery.objects.create(
            workspace=self.workspace, subscription=self.phone, work_item=item, source_local_date=self.day,
            event_kind=kind, planned_for=timezone.now(), timezone_name="UTC", source_revision="r",
            schedule_signature="s", status=ItemPushDelivery.STATUS_SENT, sent_at=timezone.now(),
        )

    def preview(self, token, user=None, *, authenticated=True):
        client = FixtureAPIClient()
        if authenticated:
            client.credentials(HTTP_AUTHORIZATION=f"Bearer {RefreshToken.for_user(user or self.user).access_token}")
        return client.post("/api/push/act/preview/", {"token": token}, format="json")

    def test_preview_shows_the_item_to_its_owner(self):
        parent = WorkItem.objects.create(workspace=self.workspace, title="پروژهٔ خانه", okr_level=WorkItem.OKR_INITIATIVE)
        item = self.task("زنگ به سارا", parent=parent, remind_time=time(14, 30), due_on=self.day - timedelta(days=1))
        self.profile.snooze_default_minutes = 30
        self.profile.save()
        response = self.preview(make_action_token(self.delivery(item, ItemPushDelivery.EVENT_SNOOZE)))
        self.assertEqual(response.status_code, 200, response.data)
        data = response.data
        self.assertEqual(data["kind"], "snooze")
        self.assertEqual(data["title"], "زنگ به سارا")
        self.assertEqual(data["parent_title"], "پروژهٔ خانه")
        self.assertEqual(data["remind_time"], "14:30")
        self.assertTrue(data["late"])
        self.assertTrue(data["jalali_due"])
        self.assertIsNone(data["acted_action"])
        self.assertEqual([c["minutes"] for c in data["snooze_choices"]], [15, 30, 60, 120])
        self.assertEqual(data["snooze_default"], 30)
        self.assertEqual(response["Cache-Control"], "no-store")

    def test_preview_reports_a_spent_token_and_refuses_bad_ones(self):
        item = self.task("کار")
        delivery = self.delivery(item)
        token = make_action_token(delivery)
        FixtureAPIClient().post("/api/push/act/", {"token": token, "action": "snooze", "minutes": 15}, format="json")
        self.assertEqual(self.preview(token).data["acted_action"], "snooze")
        self.assertEqual(self.preview(token[:-3] + "abc").status_code, 403)
        self.assertEqual(self.preview("").status_code, 400)

    def test_snooze_goes_out_when_asked_even_in_quiet_hours(self):
        delivery = self.delivery(self.task("Do later"), ItemPushDelivery.EVENT_SNOOZE)
        delivery.status = ItemPushDelivery.STATUS_SCHEDULED
        delivery.planned_for = self.at(12)
        delivery.save()
        self.profile.timezone = "Asia/Tehran"
        self.profile.quiet_start = time(15)
        self.profile.quiet_end = time(17)
        self.profile.save()
        with (
            patch("push_notifications.services.vapid_configuration_ready", return_value=True),
            patch("push_notifications.services._send_subscription", return_value=(True, None)) as send,
        ):
            self.assertTrue(_dispatch_item_delivery(delivery.pk, self.at(12)))
        send.assert_called_once()
        delivery.refresh_from_db()
        self.assertEqual(delivery.planned_for, self.at(12))

    def test_preview_requires_owner_authentication_and_action_expires_on_reregistration(self):
        item = self.task("Private reminder")
        token = make_action_token(self.delivery(item))
        other = User.objects.create_user(username="another")
        Profile.objects.create(user=other, email_verified_at=timezone.now())
        self.assertIn(self.preview(token, authenticated=False).status_code, {401, 403})
        self.assertEqual(self.preview(token, other).status_code, 403)
        client = FixtureAPIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {RefreshToken.for_user(self.user).access_token}")
        body = {"token": token, "action": "done"}
        with patch("push_notifications.views.vapid_configuration_ready", return_value=True):
            endpoint = self.phone.endpoint
            device = str(self.phone.device_id)
            self.assertEqual(client.delete(f"/api/push/subscription/?device_id={device}").status_code, 204)
            self.assertEqual(FixtureAPIClient().post("/api/push/act/", body, format="json").status_code, 403)
            response = client.post("/api/push/subscription/", {
                "device_id": device, "endpoint": endpoint, "p256dh": base64.urlsafe_b64encode(b"k" * 65).decode(),
                "auth": base64.urlsafe_b64encode(b"a" * 16).decode(),
            }, format="json")
            self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(self.preview(token).status_code, 403)
        self.assertEqual(FixtureAPIClient().post("/api/push/act/", body, format="json").status_code, 403)


class RetiredNudgeTests(_Base):
    delivery = QuickCardPreviewTests.delivery

    def test_a_nudge_queued_before_the_removal_never_goes_out(self):
        delivery = self.delivery(self.task("Old nudge"), ItemPushDelivery.EVENT_NUDGE)
        delivery.status = ItemPushDelivery.STATUS_SCHEDULED
        delivery.planned_for = timezone.now()
        delivery.save()
        with (
            patch("push_notifications.services.vapid_configuration_ready", return_value=True),
            patch("push_notifications.services._send_subscription") as send,
        ):
            self.assertFalse(_dispatch_item_delivery(delivery.pk))
        send.assert_not_called()
        delivery.refresh_from_db()
        self.assertEqual((delivery.status, delivery.error_code), (ItemPushDelivery.STATUS_SKIPPED, "feature_removed"))
