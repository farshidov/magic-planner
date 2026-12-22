from datetime import datetime, timezone as datetime_timezone
import json

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import DatabaseError, connection, transaction
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from accounts.models import Profile
from graph.models import Workspace

from .events import record_product_event
from .flags import FEATURE_FLAGS
from .models import ProductEvent, WorkspaceFeatureFlag

User = get_user_model()


class AnalyticsApiTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(
            username="analytics@example.com", email="analytics@example.com"
        )
        Profile.objects.create(user=self.user, email_verified_at=timezone.now())
        access = str(RefreshToken.for_user(self.user).access_token)
        self.client = APIClient()
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {access}")

    def set_workspace_context(self):
        if connection.vendor == "postgresql":
            with connection.cursor() as cur:
                cur.execute("SELECT set_config('app.user_id', %s, true)", [str(self.user.pk)])
                cur.execute("SELECT set_config('app.is_staff', '0', true)")

    def test_feature_flags_are_independent_and_default_off(self):
        first = self.client.get("/api/analytics/features/")
        self.assertEqual(first.status_code, 200, first.data)
        from analytics.flags import DEFAULT_ON_FLAGS

        self.assertEqual(first.data["features"], {key: key in DEFAULT_ON_FLAGS for key in FEATURE_FLAGS})

        self.set_workspace_context()
        workspace = Workspace.objects.get(owner=self.user)
        WorkspaceFeatureFlag.objects.create(
            workspace=workspace, key="weekly_planning", enabled=True
        )
        changed = self.client.get("/api/analytics/features/")
        self.assertTrue(changed.data["features"]["weekly_planning"])
        self.assertFalse(changed.data["features"]["today_primary_focus"])

    def test_simplified_shell_is_explicit_default_off_and_independent(self):
        initial = self.client.get("/api/analytics/features/")
        self.assertIs(initial.data["features"].get("simplified_shell"), False)
        self.set_workspace_context()
        workspace = Workspace.objects.get(owner=self.user)
        WorkspaceFeatureFlag.objects.create(workspace=workspace, key="simplified_shell", enabled=True)
        changed = self.client.get("/api/analytics/features/")
        self.assertTrue(changed.data["features"]["simplified_shell"])
        self.assertFalse(changed.data["features"]["weekly_planning"])
        self.assertFalse(changed.data["features"]["today_primary_focus"])
        self.set_workspace_context()
        WorkspaceFeatureFlag.objects.filter(workspace=workspace, key="simplified_shell").update(enabled=False)
        rolled_back = self.client.get("/api/analytics/features/")
        self.assertFalse(rolled_back.data["features"]["simplified_shell"])

    def test_request_log_is_structured_and_clears_workspace_context(self):
        with self.assertLogs("workgraph.request", level="INFO") as captured:
            response = self.client.get("/api/analytics/features/")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response["X-Request-ID"])
        record = json.loads(captured.output[0].split(":", 2)[2])
        self.assertEqual(record["route"], "api/analytics/features/")
        self.assertEqual(record["user_id"], self.user.pk)
        self.assertTrue(record["workspace_id"])
        self.assertEqual(record["status"], 200)
        self.assertGreaterEqual(record["duration_ms"], 0)
        self.assertNotIn(self.user.email, captured.output[0])

        with self.assertLogs("workgraph.request", level="INFO") as health_logs:
            self.client.get("/api/health/")
        health_record = json.loads(health_logs.output[0].split(":", 2)[2])
        self.assertIsNone(health_record["workspace_id"])

    def test_capture_event_is_deduplicated_and_contains_no_user_content(self):
        with self.captureOnCommitCallbacks(execute=True):
            captured = self.client.post(
                "/api/capture/",
                {"title": "private project title"},
                format="json",
                HTTP_X_APP_VERSION="0.6.0",
            )
            self.set_workspace_context()
        self.assertEqual(captured.status_code, 200, captured.data)
        event = ProductEvent.objects.get(event_name="brain_dump_submitted")
        self.assertEqual(event.app_version, "0.6.0")
        self.assertEqual(event.entity_type, "draft")
        self.assertEqual(event.properties, {"source": "capture", "had_due_date": False, "used_voice": False})
        self.assertNotIn("private project title", str(event.properties))
        self.assertEqual(len(event.session_id), 64)

        self.set_workspace_context()
        workspace = Workspace.objects.get(owner=self.user)
        with self.captureOnCommitCallbacks(execute=True):
            record_product_event(
                workspace,
                "brain_dump_submitted",
                event_key=f"brain_dump_submitted:{event.entity_id}",
                entity_type="draft",
                entity_id=event.entity_id,
                properties={"source": "capture"},
            )
        self.assertEqual(ProductEvent.objects.filter(event_key=f"brain_dump_submitted:{event.entity_id}").count(), 1)


class AnalyticsRlsTests(TestCase):
    def test_events_and_flags_are_tenant_isolated_on_postgres(self):
        if connection.vendor != "postgresql":
            self.skipTest("PostgreSQL RLS integration test")
        with connection.cursor() as cur:
            cur.execute(
                "SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname = current_user"
            )
            if cur.fetchone()[0]:
                self.skipTest("RLS must be tested with a non-bypass application role")

        user = User.objects.create_user(username="analytics-rls@example.com", email="analytics-rls@example.com")
        Profile.objects.create(user=user, email_verified_at=timezone.now())
        with connection.cursor() as cur:
            cur.execute("SELECT set_config('app.is_staff', '1', true)")
        workspace = Workspace.objects.create(owner=user)
        with connection.cursor() as cur:
            cur.execute("SELECT set_config('app.user_id', %s, true)", [str(user.pk)])
            cur.execute("SELECT set_config('app.is_staff', '0', true)")
        ProductEvent.objects.create(
            user=user,
            workspace=workspace,
            event_name="brain_dump_submitted",
            occurred_at=datetime(2026, 1, 1, tzinfo=datetime_timezone.utc),
        )
        WorkspaceFeatureFlag.objects.create(workspace=workspace, key="weekly_planning")

        with connection.cursor() as cur:
            cur.execute("SELECT set_config('app.user_id', '', true)")
            cur.execute("SELECT set_config('app.is_staff', '0', true)")
        self.assertFalse(ProductEvent.objects.filter(workspace_id=workspace.pk).exists())
        self.assertFalse(WorkspaceFeatureFlag.objects.filter(workspace_id=workspace.pk).exists())
        with self.assertRaises(DatabaseError):
            with transaction.atomic():
                WorkspaceFeatureFlag.objects.create(
                    workspace_id=workspace.pk, key="today_primary_focus", enabled=True
                )
