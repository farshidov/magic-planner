from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from accounts.models import Profile
from analytics.models import ProductEvent, WorkspaceFeatureFlag
from graph.models import WorkItem, Workspace

from .models import PrimaryFocusAssignment

User = get_user_model()


class PrimaryFocusApiTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(username="focus@example.com", email="focus@example.com")
        Profile.objects.create(user=self.user, email_verified_at=timezone.now())
        token = str(RefreshToken.for_user(self.user).access_token)
        self.client = APIClient()
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
        self.set_rls_context(self.user.pk)
        self.workspace = Workspace.objects.create(owner=self.user)

    @staticmethod
    def set_rls_context(user_id, staff=False):
        if connection.vendor == "postgresql":
            with connection.cursor() as cursor:
                cursor.execute("SELECT set_config('app.user_id', %s, false)", [str(user_id)])
                cursor.execute("SELECT set_config('app.is_staff', %s, false)", ["1" if staff else "0"])

    def enable_feature(self):
        self.set_rls_context(self.user.pk)
        WorkspaceFeatureFlag.objects.update_or_create(
            workspace=self.workspace, key="today_primary_focus", defaults={"enabled": True}
        )

    def objective(self, title="Objective", level="objective", status="not_started"):
        self.set_rls_context(self.user.pk)
        return WorkItem.objects.create(
            workspace=self.workspace,
            title=title,
            okr_level=level,
            status=status,
        )

    def set_focus(self, objective_id, expected=None, key=""):
        return self.client.post(
            "/api/planning/primary-focus/",
            {"objective_id": str(objective_id) if objective_id else None,
             "expected_assignment_id": str(expected) if expected else None,
             "idempotency_key": key},
            format="json",
        )

    def test_api_is_default_off(self):
        response = self.client.get("/api/planning/primary-focus/")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.data["code"], "feature_not_enabled")

    def test_assignment_change_preserves_history_and_emits_deduplicated_event(self):
        self.enable_feature()
        first = self.objective("پروژه اول")
        second = self.objective("پروژه دوم")

        with self.captureOnCommitCallbacks(execute=True):
            selected = self.set_focus(first.pk, key="focus-initial")
            self.assertEqual(selected.status_code, 200, selected.data)
            first_assignment = selected.data["active"]["id"]
            replay = self.set_focus(first.pk, key="focus-initial")
            self.assertEqual(replay.status_code, 200)
            self.assertEqual(replay.data["active"]["id"], first_assignment)
        self.set_rls_context(self.user.pk)
        self.assertEqual(
            ProductEvent.objects.filter(workspace=self.workspace, event_name="primary_focus_set").count(), 1
        )

        changed = self.set_focus(second.pk, expected=first_assignment, key="focus-next")
        self.assertEqual(changed.status_code, 200, changed.data)
        self.set_rls_context(self.user.pk)
        self.assertEqual(len(changed.data["history"]), 2)
        self.assertEqual(changed.data["active"]["objective"]["id"], str(second.pk))
        old = PrimaryFocusAssignment.objects.get(pk=first_assignment)
        self.assertIsNotNone(old.ended_at)
        self.assertEqual(old.objective_id, first.pk)

        cleared = self.set_focus(None, expected=changed.data["active"]["id"], key="focus-clear")
        self.assertEqual(cleared.status_code, 200, cleared.data)
        self.set_rls_context(self.user.pk)
        self.assertIsNone(cleared.data["active"])
        self.assertEqual(len(cleared.data["history"]), 2)

    def test_stale_cross_workspace_and_ineligible_objectives_fail_closed(self):
        self.enable_feature()
        one = self.objective("هدف اول")
        two = self.objective("هدف دوم")
        selected = self.set_focus(one.pk)
        assignment_id = selected.data["active"]["id"]

        stale = self.set_focus(two.pk, expected=None)
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(stale.data["code"], "stale_revision")
        self.set_rls_context(self.user.pk)
        self.assertEqual(PrimaryFocusAssignment.objects.filter(workspace=self.workspace, ended_at__isnull=True).count(), 1)

        foreign_user = User.objects.create_user(username="other@example.com", email="other@example.com")
        self.set_rls_context(foreign_user.pk)
        foreign_ws = Workspace.objects.create(owner=foreign_user)
        foreign = WorkItem.objects.create(workspace=foreign_ws, title="foreign", okr_level="objective")
        rejected = self.set_focus(foreign.pk, expected=assignment_id)
        self.assertEqual(rejected.status_code, 409)
        self.assertEqual(rejected.data["code"], "objective_unavailable")

        self.set_rls_context(self.user.pk)
        terminal = self.objective("انجام‌شده", status="done")
        ineligible = self.set_focus(terminal.pk, expected=assignment_id)
        self.assertEqual(ineligible.status_code, 409)
        self.assertEqual(ineligible.data["code"], "objective_ineligible")

        task = self.objective("not an objective", level="task")
        wrong_level = self.set_focus(task.pk, expected=assignment_id)
        self.assertEqual(wrong_level.status_code, 400)
        self.assertEqual(wrong_level.data["code"], "objective_level_invalid")

    def test_database_constraint_rejects_second_active_focus(self):
        first = self.objective("first")
        second = self.objective("second")
        now = timezone.now()
        PrimaryFocusAssignment.objects.create(workspace=self.workspace, objective=first, started_at=now)
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                PrimaryFocusAssignment.objects.create(workspace=self.workspace, objective=second, started_at=now)

    def test_trashing_the_selected_objective_ends_focus_and_keeps_history(self):
        self.enable_feature()
        objective = self.objective("retained")
        selected = self.set_focus(objective.pk)
        self.assertEqual(selected.status_code, 200, selected.data)
        deleted = self.client.delete(f"/api/items/{objective.pk}/")
        self.assertEqual(deleted.status_code, 200)
        self.set_rls_context(self.user.pk)
        self.assertFalse(WorkItem.objects.filter(pk=objective.pk).exists())
        self.assertTrue(WorkItem.all_objects.filter(pk=objective.pk).exists())
        assignment = PrimaryFocusAssignment.objects.get(objective_id=objective.pk)
        self.assertIsNotNone(assignment.ended_at)

    def test_assignment_rls_requires_workspace_context(self):
        if connection.vendor != "postgresql":
            self.skipTest("PostgreSQL RLS integration test")
        with connection.cursor() as cursor:
            cursor.execute("SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname = current_user")
            if cursor.fetchone()[0]:
                self.skipTest("RLS must be tested with a non-bypass application role")

        with connection.cursor() as cursor:
            cursor.execute("SELECT set_config('app.user_id', %s, true)", [str(self.user.pk)])
            cursor.execute("SELECT set_config('app.is_staff', '0', true)")
        item = self.objective("rls objective")
        row = PrimaryFocusAssignment.objects.create(workspace=self.workspace, objective=item, started_at=timezone.now())
        with connection.cursor() as cursor:
            cursor.execute("SELECT set_config('app.user_id', '', true)")
            cursor.execute("SELECT set_config('app.is_staff', '0', true)")
        self.assertFalse(PrimaryFocusAssignment.objects.filter(pk=row.pk).exists())
        with self.assertRaises(DatabaseError):
            with transaction.atomic():
                PrimaryFocusAssignment.objects.create(
                    workspace=self.workspace, objective=item, started_at=timezone.now()
                )
