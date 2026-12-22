from workgraph.testing import bind_fixture_owner
from rest_framework_simplejwt.tokens import AccessToken
from django.core.cache import cache
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from accounts.models import EmailChallenge, Profile
from billing.models import Plan
from analytics.models import ProductEvent
from graph.models import PackInstall, WorkItem, Workspace

User = get_user_model()


@override_settings(DEBUG=True, ECHO_MAGIC_CODES=True, EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class AuthFlowTests(TestCase):
    def setUp(self):
        cache.clear()
        Plan.objects.get_or_create(
            slug="free",
            defaults={"name": "رایگان", "monthly_request_limit": 10000, "monthly_ai_limit": 200},
        )
        self.c = APIClient()

    @override_settings(DEBUG=False, EMAIL_CHALLENGES_ENABLED=False)
    def test_password_only_signup_logs_in(self):
        r = self.c.post(
            "/api/auth/register/",
            {
                "email": "new@x.co",
                "password": "Str0ng-Passw0rd!",
                "password_confirm": "Str0ng-Passw0rd!",
            },
            format="json",
        )
        self.assertEqual(r.status_code, 201, r.data)
        self.assertIn("access", r.data)
        user = User.objects.get(email="new@x.co")
        if connection.vendor == "postgresql":
            with connection.cursor() as cursor:
                cursor.execute("SELECT set_config('app.user_id', %s, false)", [str(user.pk)])
                cursor.execute("SELECT set_config('app.is_staff', '0', false)")
        workspace = Workspace.objects.get(owner=user)
        self.assertTrue(PackInstall.objects.filter(workspace=workspace, pack=PackInstall.PACK_OKR).exists())
        self.assertEqual(
            WorkItem.objects.filter(workspace=workspace, okr_level=WorkItem.OKR_OBJECTIVE).count(),
            1,
        )
        self.c.credentials(HTTP_AUTHORIZATION=f"Bearer {r.data['access']}")
        me = self.c.get("/api/auth/me/")
        self.assertFalse(me.data["email_verified"])
        login = self.c.post(
            "/api/auth/login/",
            {"email": "new@x.co", "password": "Str0ng-Passw0rd!"},
            format="json",
        )
        self.assertEqual(login.status_code, 200)
        refresh = self.c.post("/api/auth/refresh/", {"refresh": login.data["refresh"]}, format="json")
        self.assertEqual(refresh.status_code, 200)
        self.c.credentials(HTTP_AUTHORIZATION=f"Bearer {refresh.data['access']}")
        sessions = self.c.get("/api/auth/sessions/")
        self.assertGreaterEqual(len(sessions.data["sessions"]), 1)
        out = self.c.post("/api/auth/logout/", {"refresh": refresh.data["refresh"]}, format="json")
        self.assertEqual(out.status_code, 200)
        again = self.c.post("/api/auth/refresh/", {"refresh": refresh.data["refresh"]}, format="json")
        self.assertEqual(again.status_code, 401)

    @override_settings(DEBUG=False, EMAIL_CHALLENGES_ENABLED=False)
    def test_disabled_email_flows_and_passwordless_account_ownership(self):
        for endpoint in ("magic-link", "verify", "password/forgot", "password/reset", "resend-verification", "verify-email"):
            response = self.c.post(f"/api/auth/{endpoint}/", {}, format="json")
            self.assertEqual(response.status_code, 503)
            self.assertNotIn("dev_token", response.data)
        self.assertFalse(EmailChallenge.objects.exists())
        existing = User.objects.create_user(username="prior", email="prior@example.com")
        response = self.c.post("/api/auth/register/", {
            "email": existing.email, "password": "Str0ng-Passw0rd!", "password_confirm": "Str0ng-Passw0rd!",
        }, format="json")
        self.assertEqual(response.status_code, 409)
        existing.refresh_from_db()
        self.assertFalse(existing.has_usable_password())

    @override_settings(DEBUG=False, EMAIL_CHALLENGES_ENABLED=True, ECHO_MAGIC_CODES=True)
    def test_delivered_challenge_is_private_in_production(self):
        response = self.c.post("/api/auth/magic-link/", {"identifier": "test@example.com"}, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertFalse({"dev_code", "dev_token"} & response.data.keys())

    def test_new_account_records_privacy_bounded_activation_cohort_event(self):
        with self.captureOnCommitCallbacks(execute=True):
            response = self.c.post(
                "/api/auth/register/",
                {
                    "email": "cohort@x.co",
                    "password": "Str0ng-Passw0rd!",
                    "password_confirm": "Str0ng-Passw0rd!",
                },
                format="json",
                HTTP_X_APP_VERSION="0.5.0",
            )
        self.assertEqual(response.status_code, 201, response.data)
        user = User.objects.get(email="cohort@x.co")
        if connection.vendor == "postgresql":
            with connection.cursor() as cursor:
                cursor.execute("SELECT set_config('app.user_id', %s, false)", [str(user.pk)])
                cursor.execute("SELECT set_config('app.is_staff', '0', false)")
        event = ProductEvent.objects.get(user=user, event_name="account_created")
        self.assertEqual(event.app_version, "0.5.0")
        self.assertEqual(event.properties, {})
        self.assertEqual(event.entity_type, "account")

    @override_settings(DEBUG=False, EMAIL_CHALLENGES_ENABLED=False)
    def test_password_only_login_keeps_email_unverified(self):
        user = User.objects.create_user(username="stuck@x.co", email="stuck@x.co", password="Str0ng-Passw0rd!")
        Profile.objects.create(user=user)
        login = self.c.post(
            "/api/auth/login/",
            {"email": "stuck@x.co", "password": "Str0ng-Passw0rd!"},
            format="json",
        )
        self.assertEqual(login.status_code, 200, login.data)
        if connection.vendor == "postgresql":
            with connection.cursor() as cursor:
                cursor.execute("SELECT set_config('app.user_id', %s, false)", [str(user.pk)])
                cursor.execute("SELECT set_config('app.is_staff', '0', false)")
        workspace = Workspace.objects.get(owner=user)
        self.assertTrue(PackInstall.objects.filter(workspace=workspace, pack=PackInstall.PACK_OKR).exists())
        self.assertEqual(
            WorkItem.objects.filter(workspace=workspace, okr_level=WorkItem.OKR_OBJECTIVE).count(),
            1,
        )
        self.c.credentials(HTTP_AUTHORIZATION=f"Bearer {login.data['access']}")
        me = self.c.get("/api/auth/me/")
        self.assertFalse(me.data["email_verified"])

    def test_login_tolerates_unexpanded_proxy_ip(self):
        user = User.objects.create_user(username="ip@x.co", email="ip@x.co", password="Str0ng-Passw0rd!")
        Profile.objects.create(user=user, email_verified_at=timezone.now())
        r = self.c.post(
            "/api/auth/login/",
            {"email": "ip@x.co", "password": "Str0ng-Passw0rd!"},
            format="json",
            HTTP_X_FORWARDED_FOR="{remote_ip}",
            HTTP_X_REAL_IP="{remote_ip}",
        )
        self.assertEqual(r.status_code, 200, r.data)
        self.assertIn("access", r.data)

    def test_password_reset(self):
        user = User.objects.create_user(username="r@x.co", email="r@x.co", password="Old-Passw0rd!")
        Profile.objects.create(user=user, email_verified_at=timezone.now())
        r = self.c.post("/api/auth/password/forgot/", {"email": "r@x.co"}, format="json")
        self.assertEqual(r.status_code, 200)
        code = r.data["dev_code"]
        reset = self.c.post(
            "/api/auth/password/reset/",
            {
                "email": "r@x.co",
                "code": code,
                "password": "New-Passw0rd!",
                "password_confirm": "New-Passw0rd!",
            },
            format="json",
        )
        self.assertEqual(reset.status_code, 200, reset.data)
        login = self.c.post(
            "/api/auth/login/",
            {"email": "r@x.co", "password": "New-Passw0rd!"},
            format="json",
        )
        self.assertEqual(login.status_code, 200)

    def test_magic_hashes_code(self):
        r = self.c.post(
            "/api/auth/magic-link/",
            {"identifier": "m@x.co", "method": "email"},
            format="json",
        )
        self.assertEqual(r.status_code, 200)
        row = EmailChallenge.objects.get(identifier="m@x.co")
        self.assertNotEqual(row.code_hash, r.data["dev_code"])
        self.assertEqual(len(row.code_hash), 64)
        v = self.c.post(
            "/api/auth/verify/",
            {"identifier": "m@x.co", "code": r.data["dev_code"]},
            format="json",
        )
        self.assertEqual(v.status_code, 200)
        self.c.credentials(HTTP_AUTHORIZATION=f"Bearer {v.data['access']}")
        today = self.c.get("/api/today/")
        self.assertEqual(today.status_code, 200)

    def test_staff_usage(self):
        staff = User.objects.create_user(username="admin@x.co", email="admin@x.co", password="Adm1n-Passw0rd!")
        staff.is_staff = True
        staff.save()
        Profile.objects.create(user=staff, email_verified_at=timezone.now())
        login = self.c.post(
            "/api/auth/login/",
            {"email": "admin@x.co", "password": "Adm1n-Passw0rd!"},
            format="json",
        )
        self.assertEqual(login.status_code, 200)
        self.c.credentials(HTTP_AUTHORIZATION=f"Bearer {login.data['access']}")
        r = self.c.get("/api/auth/admin/usage/")
        self.assertEqual(r.status_code, 200)
        self.assertIn("users", r.data)

    def test_forgot_unknown_email_same_shape(self):
        r = self.c.post("/api/auth/password/forgot/", {"email": "nope@x.co"}, format="json")
        self.assertEqual(r.status_code, 200)
        self.assertNotIn("dev_code", r.data)

    def test_unverified_cannot_use_graph(self):
        user = User.objects.create_user(username="u@x.co", email="u@x.co", password="Str0ng-Passw0rd!")
        Profile.objects.create(user=user)
        token = str(RefreshToken.for_user(user).access_token)
        self.c.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
        self.assertEqual(self.c.get("/api/today/").status_code, 403)

    def test_change_password_revokes_old_refresh(self):
        user = User.objects.create_user(username="p@x.co", email="p@x.co", password="Old-Passw0rd!")
        Profile.objects.create(user=user, email_verified_at=timezone.now())
        login = self.c.post(
            "/api/auth/login/",
            {"email": "p@x.co", "password": "Old-Passw0rd!"},
            format="json",
        )
        old_refresh = login.data["refresh"]
        self.c.credentials(HTTP_AUTHORIZATION=f"Bearer {login.data['access']}")
        changed = self.c.post(
            "/api/auth/password/change/",
            {
                "current_password": "Old-Passw0rd!",
                "password": "New-Passw0rd!",
                "password_confirm": "New-Passw0rd!",
            },
            format="json",
        )
        self.assertEqual(changed.status_code, 200, changed.data)
        stale = self.c.post("/api/auth/refresh/", {"refresh": old_refresh}, format="json")
        self.assertEqual(stale.status_code, 401)

    def test_staff_can_assign_plan(self):
        Plan.objects.get_or_create(
            slug="plus",
            defaults={"name": "پلاس", "monthly_request_limit": 100000, "monthly_ai_limit": 2000, "is_active": False},
        )
        staff = User.objects.create_user(username="admin2@x.co", email="admin2@x.co", password="Adm1n-Passw0rd!")
        staff.is_staff = True
        staff.save()
        Profile.objects.create(user=staff, email_verified_at=timezone.now())
        other = User.objects.create_user(username="c@x.co", email="c@x.co", password="Str0ng-Passw0rd!")
        Profile.objects.create(user=other, email_verified_at=timezone.now())
        login = self.c.post(
            "/api/auth/login/",
            {"email": "admin2@x.co", "password": "Adm1n-Passw0rd!"},
            format="json",
        )
        self.c.credentials(HTTP_AUTHORIZATION=f"Bearer {login.data['access']}")
        r = self.c.patch(f"/api/auth/admin/users/{other.id}/", {"plan": "plus"}, format="json")
        self.assertEqual(r.status_code, 200, r.data)
        other.refresh_from_db()
        from billing.models import Subscription

        self.assertEqual(Subscription.objects.get(user=other).plan.slug, "plus")


@override_settings(EMAIL_CHALLENGES_ENABLED=True, ECHO_MAGIC_CODES=False, DEBUG=False, EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class VerifyRequiredTests(TestCase):
    def setUp(self):
        cache.clear()
        Plan.objects.get_or_create(
            slug="free",
            defaults={"name": "رایگان", "monthly_request_limit": 10000, "monthly_ai_limit": 200},
        )
        self.c = APIClient()

    def test_register_requires_verify_when_echo_off(self):
        r = self.c.post(
            "/api/auth/register/",
            {
                "email": "gate@x.co",
                "password": "Str0ng-Passw0rd!",
                "password_confirm": "Str0ng-Passw0rd!",
            },
            format="json",
        )
        self.assertEqual(r.status_code, 201)
        self.assertNotIn("access", r.data)
        blocked = self.c.post(
            "/api/auth/login/",
            {"email": "gate@x.co", "password": "Str0ng-Passw0rd!"},
            format="json",
        )
        self.assertEqual(blocked.status_code, 403)
        row = EmailChallenge.objects.filter(identifier="gate@x.co", kind="verify").first()
        self.assertIsNotNone(row)

    def test_verify_accepts_persian_digits(self):
        self.c.post(
            "/api/auth/register/",
            {
                "email": "fa@x.co",
                "password": "Str0ng-Passw0rd!",
                "password_confirm": "Str0ng-Passw0rd!",
            },
            format="json",
        )
        _, code, _ = EmailChallenge.issue("fa@x.co", kind=EmailChallenge.KIND_VERIFY)
        persian = code.translate(str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹"))
        v = self.c.post(
            "/api/auth/verify-email/",
            {"email": "fa@x.co", "code": persian},
            format="json",
        )
        self.assertEqual(v.status_code, 200, v.data)
        self.assertIn("access", v.data)


@override_settings(GLOBAL_AI_DAILY_CAP=1, ENFORCE_PLAN_LIMITS=False)
class AiDailyCapTests(TestCase):
    def test_second_provider_bound_coach_call_hits_daily_cap(self):
        cache.clear()
        Plan.objects.get_or_create(
            slug="free",
            defaults={"name": "رایگان", "monthly_request_limit": 10000, "monthly_ai_limit": 200},
        )
        user = User.objects.create_user(username="cap@x.co", email="cap@x.co", password="Str0ng-Passw0rd!")
        Profile.objects.create(user=user, email_verified_at=timezone.now())
        token = str(RefreshToken.for_user(user).access_token)
        c = APIClient()
        c.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
        for unused in range(2):
            greeting = c.post("/api/coach/say/", {"text": "سلام", "chip": "create"}, format="json")
            self.assertEqual(greeting.status_code, 200, greeting.data)
        first = c.post("/api/coach/", {"title": "رشد فروش", "okr_level": "objective"}, format="json")
        self.assertEqual(first.status_code, 200, first.data)
        second = c.post("/api/coach/", {"title": "رشد فروش", "okr_level": "objective"}, format="json")
        self.assertEqual(second.status_code, 429)
        self.assertEqual(second.json()["kind"], "ai_daily")


class MyUsageApiTests(TestCase):
    def test_user_sees_only_their_month_cost_and_tokens(self):
        from billing.models import AiUsageEvent
        from graph.models import Workspace
        from rest_framework.test import APIClient
        from rest_framework_simplejwt.tokens import AccessToken

        user = User.objects.create_user(username="usage-me", email="usage-me@example.test")
        other = User.objects.create_user(username="usage-other", email="usage-other@example.test")
        bind_fixture_owner(user)
        ws = Workspace.objects.create(owner=user)
        AiUsageEvent.objects.create(user=user, workspace=ws, provider="openai", service="llm", model="gpt-6-luna", request_id="u1", input_tokens=1000, output_tokens=200, cost_microusd=200)
        AiUsageEvent.objects.create(user=user, workspace=ws, provider="openai", service="realtime", model="gpt-live-1", request_id="u2", duration_seconds=60, cost_microusd=50000)
        bind_fixture_owner(other)
        ows = Workspace.objects.create(owner=other)
        AiUsageEvent.objects.create(user=other, workspace=ows, provider="openai", service="llm", model="gpt-6-luna", request_id="o1", input_tokens=9, output_tokens=9, cost_microusd=9)
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION="Bearer " + str(AccessToken.for_user(user)))
        response = client.get("/api/auth/usage/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["totals"]["cost_microusd"], 50200)
        self.assertEqual(response.data["totals"]["input_tokens"], 1000)
        self.assertEqual(response.data["totals"]["live_seconds"], 60.0)
        self.assertEqual(len(response.data["models"]), 2)
