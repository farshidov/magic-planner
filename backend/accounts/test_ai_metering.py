from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone

from billing.models import UsageDay
from .middleware import _ai_path, _limit_reason
from .models import Profile


class TerminalUsageQuotaTests(TestCase):
    @override_settings(GLOBAL_AI_DAILY_CAP=1, ENFORCE_PLAN_LIMITS=True)
    def test_closing_sessions_is_allowed_after_both_usage_caps(self):
        from accounts.services import ensure_subscription

        user = get_user_model().objects.create_user(username="terminal-quota")
        subscription = ensure_subscription(user)
        subscription.plan.monthly_request_limit = 1
        subscription.plan.save(update_fields=["monthly_request_limit"])
        UsageDay.objects.create(user=user, day=timezone.localdate(), request_count=2, ai_count=2)
        for path in ("/api/coach/realtime/end/", "/api/audio/live/end/"):
            self.assertIsNone(_limit_reason(user, path))
        self.assertEqual(_limit_reason(user, "/api/audio/transcribe/"), "ai_daily")


class SpendingRoutesTests(TestCase):
    def test_only_provider_bound_posts_are_spending_routes(self):
        spending = (
            "/api/coach/", "/api/hierarchy/propose-attach/",
            "/api/goal-breakdown/01234567-89ab-cdef-0123-456789abcdef/",
            "/api/coach/realtime/", "/api/coach/realtime/delegate/",
            "/api/audio/transcribe/", "/api/audio/live/",
        )
        for path in spending:
            with self.subTest(path=path):
                self.assertTrue(_ai_path(path, "POST"))
                self.assertFalse(_ai_path(path, "GET"))
        for path in ("/api/coach/say/", "/api/coach/tool/", "/api/coach/prefs/",
                     "/api/coach/memory/", "/api/coach/session/",
                     "/api/coach/realtime/end/", "/api/audio/live/end/",
                     "/api/audio/live/status/", "/api/goal-breakdown/not-a-uuid/"):
            with self.subTest(path=path):
                self.assertFalse(_ai_path(path, "POST"))

    @override_settings(GLOBAL_AI_DAILY_CAP=1, ENFORCE_PLAN_LIMITS=False)
    def test_session_settings_and_memory_work_at_exhausted_ai_cap(self):
        user = get_user_model().objects.create_user(username="settings-quota")
        Profile.objects.create(user=user, email_verified_at=timezone.now())
        self.client.force_login(user)
        usage = UsageDay.objects.create(user=user, day=timezone.localdate(), ai_count=1)
        for _ in range(2):
            self.assertEqual(self.client.get("/api/coach/session/").status_code, 200)
            self.assertEqual(self.client.get("/api/coach/prefs/").status_code, 200)
        self.assertEqual(self.client.patch("/api/coach/prefs/", data='{}', content_type="application/json").status_code, 200)
        created = self.client.post("/api/coach/memory/", data='{"content":"Remember this"}', content_type="application/json")
        self.assertEqual(created.status_code, 201)
        self.assertEqual(self.client.get("/api/coach/memory/").status_code, 200)
        self.assertEqual(self.client.delete(f"/api/coach/memory/{created.json()['id']}/").status_code, 200)
        usage.refresh_from_db()
        self.assertEqual(usage.ai_count, 1)

    @override_settings(GLOBAL_AI_DAILY_CAP=2, ENFORCE_PLAN_LIMITS=False)
    def test_provider_post_reserves_once(self):
        user = get_user_model().objects.create_user(username="provider-quota")
        Profile.objects.create(user=user, email_verified_at=timezone.now())
        self.client.force_login(user)
        self.client.post("/api/audio/transcribe/")
        self.assertEqual(UsageDay.objects.get(user=user, day=timezone.localdate()).ai_count, 1)
