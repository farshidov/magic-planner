import io
import json
import urllib.error
from unittest.mock import patch

import requests
from workgraph.testing import bind_fixture_owner
from rest_framework_simplejwt.tokens import AccessToken
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient, APIRequestFactory, force_authenticate

from ai import quota
from accounts.models import Profile

QUOTA_BODY = json.dumps({"error": {"message": "You have no credits remaining.", "type": "insufficient_quota", "code": "credit_balance_exhausted"}})
RATE_BODY = json.dumps({"error": {"message": "Rate limit reached", "type": "requests", "code": "rate_limit_exceeded"}})


def http_error(status=429, body=QUOTA_BODY):
    return urllib.error.HTTPError("https://api.openai.com/v1/responses", status, "err", {}, io.BytesIO(body.encode()))


class QuotaDetectionTests(TestCase):
    def setUp(self):
        cache.clear()

    def test_recognises_only_the_out_of_credit_refusal(self):
        self.assertTrue(quota.is_quota_error(429, QUOTA_BODY))
        self.assertTrue(quota.is_quota_error(429, QUOTA_BODY.encode()))
        self.assertTrue(quota.is_quota_error(429, json.loads(QUOTA_BODY)))
        self.assertTrue(quota.is_quota_error(429, {"error": {"type": "insufficient_quota"}}))
        self.assertFalse(quota.is_quota_error(429, RATE_BODY))
        self.assertFalse(quota.is_quota_error(400, QUOTA_BODY))
        self.assertFalse(quota.is_quota_error(429, "not json"))

    def test_report_sets_state_and_notifies_staff_once_until_cleared(self):
        with patch("push_notifications.tasks.notify_staff_ai_quota_task.apply_async") as notify:
            quota.report_quota_exhausted("realtime")
            quota.report_quota_exhausted("llm")
            self.assertEqual(notify.call_count, 1)
            self.assertEqual(quota.quota_state()["source"], "llm")
            quota.clear_quota_exhausted()
            self.assertIsNone(quota.quota_state())
            quota.report_quota_exhausted("assistant")
            self.assertEqual(notify.call_count, 2)

    def test_report_survives_a_broker_failure(self):
        with patch("push_notifications.tasks.notify_staff_ai_quota_task.apply_async", side_effect=OSError("broker down")):
            quota.report_quota_exhausted("realtime")
        self.assertIsNotNone(quota.quota_state())

    def test_hit_since_only_counts_refusals_after_the_request_started(self):
        with patch("push_notifications.tasks.notify_staff_ai_quota_task.apply_async"):
            quota.report_quota_exhausted("llm")
            later = timezone.now()
            self.assertFalse(quota.hit_since(later))
            quota.report_quota_exhausted("llm")
            self.assertTrue(quota.hit_since(later))


@patch("push_notifications.tasks.notify_staff_ai_quota_task.apply_async")
class ProviderClientTests(TestCase):
    def setUp(self):
        cache.clear()

    def test_assistant_provider_maps_quota_to_ai_unavailable(self, notify):
        from ai.personal_provider import PersonalProviderError, _post

        with patch("ai.personal_provider.urllib.request.urlopen", side_effect=http_error()):
            with self.assertRaises(PersonalProviderError) as raised:
                _post({"model": "m"}, "key", 5)
        self.assertEqual((raised.exception.code, raised.exception.status), ("ai_unavailable", 503))
        self.assertIsNotNone(quota.quota_state())
        notify.assert_called_once()

    def test_assistant_provider_keeps_other_rejections(self, notify):
        from ai.personal_provider import PersonalProviderError, _post

        with patch("ai.personal_provider.urllib.request.urlopen", side_effect=http_error(body=RATE_BODY)):
            with self.assertRaises(PersonalProviderError) as raised:
                _post({"model": "m"}, "key", 5)
        self.assertEqual(raised.exception.code, "provider_rejected_request")
        self.assertIsNone(quota.quota_state())

    def test_llm_client_maps_quota_to_ai_unavailable(self, notify):
        from graph.attach_llm import AttachLLMError, _post

        with patch("graph.attach_llm.urllib.request.urlopen", side_effect=http_error()):
            with self.assertRaises(AttachLLMError) as raised:
                _post("https://api.openai.com/v1/responses", {}, "key")
        self.assertTrue(raised.exception.ai_unavailable)
        self.assertEqual(raised.exception.status, 503)
        self.assertEqual(raised.exception.detail, quota.AI_UNAVAILABLE_FA)


@patch("push_notifications.tasks.notify_staff_ai_quota_task.apply_async")
class ViewTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = get_user_model().objects.create_user(username="q@test.local", email="q@test.local", password="Str0ng-Passw0rd!", is_staff=True)
        Profile.objects.create(user=self.user, email_verified_at=timezone.now())
        self.client = APIClient()
        bind_fixture_owner(self.user)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {AccessToken.for_user(self.user)}")

    @override_settings(OPENAI_API_KEY="fixture-only", OPENAI_REALTIME_MODEL="gpt-realtime-legacy")
    def test_voice_start_says_ai_is_unavailable(self, notify):
        with patch("graph.realtime._post_calls", return_value=(429, QUOTA_BODY)):
            response = self.client.post("/api/coach/realtime/", {"sdp": "v=0\r\ns=-\r\nt=0 0\r\n"}, format="json")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.data, quota.ai_unavailable_payload())
        notify.assert_called_once()

    @override_settings(LIVE_TRANSCRIPTION_ENABLED=True, OPENAI_API_KEY="fixture-only")
    def test_dictation_start_says_ai_is_unavailable(self, notify):
        from graph.transcription_views import live_transcription_start

        refused = requests.Response()
        refused.status_code = 429
        refused._content = QUOTA_BODY.encode()
        request = APIRequestFactory().post("/api/audio/live/", {}, format="json")
        force_authenticate(request, self.user)
        with patch("graph.transcription_views.mint_live_transcription", side_effect=requests.HTTPError(response=refused)):
            response = live_transcription_start(request)
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.data["code"], "ai_unavailable")

    def test_staff_usage_shows_the_outage(self, notify):
        self.assertIsNone(self.client.get("/api/auth/admin/usage/").data["ai_quota"])
        quota.report_quota_exhausted("realtime")
        self.assertEqual(self.client.get("/api/auth/admin/usage/").data["ai_quota"]["source"], "realtime")


class StaffNoticeTests(TestCase):
    def test_pushes_only_to_active_staff_devices(self):
        import uuid

        from push_notifications.models import WebPushSubscription
        from push_notifications.services import notify_staff_ai_quota

        users = get_user_model().objects
        staff = users.create_user(username="admin@test.local", is_staff=True)
        member = users.create_user(username="member@test.local")
        for owner in (staff, member):
            bind_fixture_owner(owner)
            WebPushSubscription.objects.create(user=owner, device_id=uuid.uuid4(), endpoint=f"https://push.example/{owner.pk}",
                                               endpoint_hash=uuid.uuid4().hex, p256dh="k", auth="a")
        with patch("push_notifications.services.vapid_configuration_ready", return_value=True), \
                patch("push_notifications.services._send_subscription", return_value=(True, None)) as send:
            self.assertEqual(notify_staff_ai_quota("realtime"), 1)
        self.assertEqual(send.call_args.args[0].user_id, staff.pk)
        self.assertEqual(send.call_args.args[1]["tag"], "ai-quota-exhausted")
