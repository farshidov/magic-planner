from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import IntegrityError, connection, transaction
from django.db.utils import DatabaseError
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from accounts.models import Profile
from analytics.models import ProductEvent, WorkspaceFeatureFlag
from graph.models import WorkItem, Workspace
from graph.dates import local_today

from .models import PrimaryFocusAssignment, StrategicCommitment
from .recommendations import eligible_strategic_tasks

User = get_user_model()


class CommitmentApiTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(username="commit@example.com", email="commit@example.com")
        Profile.objects.create(user=self.user, email_verified_at=timezone.now())
        self.client = APIClient()
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {RefreshToken.for_user(self.user).access_token}")
        self.set_context(self.user.pk)
        self.workspace = Workspace.objects.create(owner=self.user)
        self.day = local_today()

    def set_context(self, user_id=None, staff=False):
        if connection.vendor == "postgresql":
            with connection.cursor() as cursor:
                cursor.execute("SELECT set_config('app.user_id', %s, false)", [str(user_id or "")])
                cursor.execute("SELECT set_config('app.is_staff', %s, false)", ["1" if staff else "0"])

    def enable(self, *keys):
        self.set_context(self.user.pk)
        for key in keys or ("weekly_planning",):
            WorkspaceFeatureFlag.objects.update_or_create(
                workspace=self.workspace, key=key, defaults={"enabled": True}
            )

    def tree_task(self, title, *, urgency=None, importance=None, due_on=None, defer_on=None):
        self.set_context(self.user.pk)
        objective = WorkItem.objects.create(
            workspace=self.workspace, title=f"هدف {title}", okr_level="objective"
        )
        result = WorkItem.objects.create(
            workspace=self.workspace, title=f"نتیجه {title}", okr_level="key_result", parent=objective
        )
        initiative = WorkItem.objects.create(
            workspace=self.workspace, title=f"ابتکار {title}", okr_level="initiative", parent=result
        )
        task = WorkItem.objects.create(
            workspace=self.workspace,
            title=title,
            okr_level="task",
            parent=initiative,
            urgency=urgency,
            importance=importance,
            due_on=due_on,
            defer_on=defer_on,
        )
        return objective, result, initiative, task

    def set_focus(self, objective_id, expected=None):
        self.enable("today_primary_focus", "weekly_planning")
        response = self.client.post(
            "/api/planning/primary-focus/",
            {"objective_id": str(objective_id), "expected_assignment_id": expected},
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.data)
        return response.data["active"]["id"]

    def set_commitment(self, task_id, *, expected=None, key="commit-set", day=None):
        return self.client.post(
            "/api/planning/commitments/",
            {
                "task_id": str(task_id),
                "date": (day or self.day).isoformat(),
                "expected_commitment_id": str(expected) if expected else None,
                "idempotency_key": key,
            },
            format="json",
        )

    def test_new_planning_api_is_default_off(self):
        self.assertEqual(self.client.get("/api/planning/today/").status_code, 404)
        self.assertEqual(self.client.get("/api/planning/commitments/").status_code, 404)

    def test_recommendation_prefers_focus_and_explains_obligations_deterministically(self):
        self.enable("today_primary_focus", "weekly_planning")
        objective, _, focused_initiative, focused_task = self.tree_task("پیشبرد محصول", importance=1)
        second_focused_task = WorkItem.objects.create(
            workspace=self.workspace,
            title="کار دیگر روی تمرکز",
            okr_level="task",
            parent=focused_initiative,
        )
        other_objective, _, _, other_task = self.tree_task("گزارش فردا", due_on=self.day + timedelta(days=1), importance=9)
        _, _, _, deferred_task = self.tree_task(
            "بعداً", defer_on=self.day + timedelta(days=1), urgency=5
        )
        _, _, _, decomposed_task = self.tree_task("نیازمند خردشدن")
        WorkItem.objects.create(
            workspace=self.workspace,
            title="زیرکار ناسازگار",
            okr_level="task",
            parent=decomposed_task,
        )
        _, _, inactive_initiative, inactive_task = self.tree_task("ابتکار غیرفعال", due_on=self.day)
        inactive_initiative.status = WorkItem.STATUS_DROPPED
        inactive_initiative.save(update_fields=["status"])
        orphan = WorkItem.objects.create(
            workspace=self.workspace, title="کار عملیاتی امروز", okr_level="task", due_on=self.day
        )
        pinned_orphan = WorkItem.objects.create(
            workspace=self.workspace, title="کار سنجاق‌شده", okr_level="task", user_pin_rank=1
        )
        candidates = eligible_strategic_tasks(self.workspace, self.day)
        candidate_ids = {item.pk for item in candidates}
        self.assertIn(focused_task.pk, candidate_ids)
        self.assertIn(second_focused_task.pk, candidate_ids)
        self.assertNotIn(deferred_task.pk, candidate_ids)
        self.assertNotIn(decomposed_task.pk, candidate_ids)
        self.assertNotIn(inactive_task.pk, candidate_ids)
        self.assertNotIn(orphan.pk, candidate_ids)
        self.assertNotIn(pinned_orphan.pk, candidate_ids)
        focus_id = self.set_focus(objective.pk)

        with self.captureOnCommitCallbacks(execute=True):
            first = self.client.get("/api/planning/today/")
            self.assertEqual(first.status_code, 200, first.data)
            self.assertEqual(first.data["must_win"]["kind"], "recommendation")
            self.assertEqual(first.data["must_win"]["task"]["id"], str(focused_task.pk))
            self.assertEqual(first.data["must_win"]["task"]["updated_at"], focused_task.updated_at.isoformat())
            self.assertIn("user_pin_rank", first.data["must_win"]["task"])
            self.assertIn("primary_focus", first.data["must_win"]["reason_codes"])
            self.assertEqual({row["id"] for row in first.data["must_do"]}, {str(orphan.pk), str(pinned_orphan.pk)})
            self.assertNotIn(str(inactive_task.pk), [row["id"] for row in first.data["other"]])
            self.assertNotIn(str(deferred_task.pk), [row["id"] for row in first.data["must_do"]])

        second = self.client.get("/api/planning/today/")
        self.assertEqual(second.data["must_win"]["task"]["id"], str(focused_task.pk))
        self.assertEqual(first.data["must_win"]["reason_codes"], second.data["must_win"]["reason_codes"])
        self.assertNotIn("alternatives", second.data)
        alternatives = self.client.get("/api/planning/today/?alternatives=1")
        self.assertEqual([row["task"]["id"] for row in alternatives.data["alternatives"]], [str(second_focused_task.pk)])
        self.set_context(self.user.pk)
        self.assertEqual(
            ProductEvent.objects.filter(workspace=self.workspace, event_name="must_win_recommended").count(), 1
        )
        self.assertFalse(StrategicCommitment.objects.filter(workspace=self.workspace).exists())

        focus_id = self.set_focus(other_objective.pk, expected=focus_id)
        changed_focus = self.client.get("/api/planning/today/")
        self.assertEqual(changed_focus.data["must_win"]["task"]["id"], str(other_task.pk))
        self.set_focus(objective.pk, expected=focus_id)

        # A due-today obligation outside the focus has an explicit policy exception.
        self.set_context(self.user.pk)
        other_task.due_on = self.day
        other_task.save(update_fields=["due_on"])
        obligation = self.client.get("/api/planning/today/")
        self.assertEqual(obligation.data["must_win"]["task"]["id"], str(other_task.pk))
        self.assertIn("due_today", obligation.data["must_win"]["reason_codes"])

        self.set_context(self.user.pk)
        other_task.user_pin_rank = 1
        other_task.due_on = self.day + timedelta(days=2)
        other_task.save(update_fields=["user_pin_rank", "due_on"])
        pinned = self.client.get("/api/planning/today/")
        self.assertEqual(pinned.data["must_win"]["task"]["id"], str(other_task.pk))
        self.assertIn("user_pin", pinned.data["must_win"]["reason_codes"])

    def test_empty_candidate_set_returns_clear_empty_must_win(self):
        self.enable()
        response = self.client.get("/api/planning/today/")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["must_win"]["kind"], "empty")
        self.assertIsNone(response.data["must_win"]["task"])
        self.assertEqual(response.data["must_do"], [])

    def test_recommendation_analytics_track_fallback_and_explicit_override(self):
        self.enable()
        _, _, _, first = self.tree_task("اولین کار")
        _, _, _, second = self.tree_task("کار جایگزین")
        with self.captureOnCommitCallbacks(execute=True):
            recommendation = self.client.get("/api/planning/today/")
            self.assertEqual(recommendation.status_code, 200, recommendation.data)
            recommended_id = recommendation.data["must_win"]["task"]["id"]
            self.assertIn(recommended_id, {str(first.pk), str(second.pk)})
            alternative_id = str(second.pk) if recommended_id == str(first.pk) else str(first.pk)
            committed = self.set_commitment(
                alternative_id,
                key="analytics-override",
            )
            self.assertEqual(committed.status_code, 201, committed.data)

        self.set_context(self.user.pk)
        recommended_event = ProductEvent.objects.get(workspace=self.workspace, event_name="must_win_recommended")
        committed_event = ProductEvent.objects.get(workspace=self.workspace, event_name="must_win_committed")
        self.assertTrue(recommended_event.properties["fallback"])
        self.assertTrue(committed_event.properties["overridden"])

    def test_set_replay_swap_stale_conflict_and_cancellation(self):
        self.enable()
        _, _, _, first_task = self.tree_task("اول")
        _, _, _, second_task = self.tree_task("دوم")
        initial = self.set_commitment(first_task.pk, key="same-operation")
        self.assertEqual(initial.status_code, 201, initial.data)
        old_id = initial.data["commitment"]["id"]
        replay = self.set_commitment(first_task.pk, key="same-operation")
        self.assertEqual(replay.status_code, 201)
        self.assertEqual(replay.data["commitment"]["id"], old_id)

        conflicting = self.set_commitment(second_task.pk, key="other-operation")
        self.assertEqual(conflicting.status_code, 409)
        self.assertEqual(conflicting.data["code"], "stale_revision")
        swapped = self.set_commitment(second_task.pk, expected=old_id, key="swap")
        self.assertEqual(swapped.status_code, 201, swapped.data)
        new_id = swapped.data["commitment"]["id"]
        stale = self.set_commitment(first_task.pk, expected=old_id, key="stale-after-swap")
        self.assertEqual(stale.status_code, 409)

        self.set_context(self.user.pk)
        old = StrategicCommitment.objects.get(pk=old_id)
        self.assertEqual(old.status, StrategicCommitment.STATUS_CANCELLED)
        self.assertEqual(StrategicCommitment.objects.filter(workspace=self.workspace, date=self.day, status__in=["planned", "active"]).count(), 1)

        cancelled = self.client.post(
            f"/api/planning/commitments/{new_id}/cancel/", {"idempotency_key": "cancel"}, format="json"
        )
        self.assertEqual(cancelled.status_code, 200, cancelled.data)
        cleared = self.client.get("/api/planning/today/")
        self.assertEqual(cleared.data["must_win"]["kind"], "recommendation")
        self.set_context(self.user.pk)
        self.assertEqual(
            StrategicCommitment.objects.filter(
                workspace=self.workspace, date=self.day, status__in=["planned", "active"]
            ).count(),
            0,
        )

    def test_reschedule_links_old_and_new_records_and_keeps_single_active_day(self):
        self.enable()
        _, _, _, task = self.tree_task("ادامه کار")
        initial = self.set_commitment(task.pk, key="reschedule-origin")
        commitment_id = initial.data["commitment"]["id"]
        tomorrow = self.day + timedelta(days=1)
        moved = self.client.post(
            f"/api/planning/commitments/{commitment_id}/reschedule/",
            {"date": tomorrow.isoformat(), "idempotency_key": "move"},
            format="json",
        )
        self.assertEqual(moved.status_code, 201, moved.data)
        successor_id = moved.data["commitment"]["id"]
        self.set_context(self.user.pk)
        original = StrategicCommitment.objects.get(pk=commitment_id)
        successor = StrategicCommitment.objects.get(pk=successor_id)
        self.assertEqual(original.status, StrategicCommitment.STATUS_RESCHEDULED)
        self.assertEqual(original.rescheduled_to_id, successor.pk)
        self.assertEqual(successor.rescheduled_from_id, original.pk)
        self.assertEqual(successor.date, tomorrow)

    def test_start_establishes_commitment_and_is_idempotent(self):
        self.enable()
        _, _, _, task = self.tree_task("شروع امروز")
        body = {
            "task_id": str(task.pk),
            "date": self.day.isoformat(),
            "expected_commitment_id": None,
            "idempotency_key": "start-once",
        }
        with self.captureOnCommitCallbacks(execute=True):
            started = self.client.post("/api/planning/commitments/start/", body, format="json")
            self.assertEqual(started.status_code, 201, started.data)
            self.assertEqual(started.data["commitment"]["status"], "active")
            replay = self.client.post("/api/planning/commitments/start/", body, format="json")
            self.assertEqual(replay.data["commitment"]["id"], started.data["commitment"]["id"])
        self.set_context(self.user.pk)
        self.assertEqual(
            ProductEvent.objects.filter(workspace=self.workspace, event_name="execution_started").count(), 1
        )

    def test_only_one_active_commitment_per_workspace_and_day(self):
        self.set_context(self.user.pk)
        _, _, _, first = self.tree_task("اول")
        _, _, _, second = self.tree_task("دوم")
        now = timezone.now()
        StrategicCommitment.objects.create(
            workspace=self.workspace, date=self.day, task=first, source="daily_recommendation", planned_at=now
        )
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                StrategicCommitment.objects.create(
                    workspace=self.workspace, date=self.day, task=second,
                    source="daily_recommendation", planned_at=now,
                )

    def test_commitment_rls_requires_workspace_context(self):
        if connection.vendor != "postgresql":
            self.skipTest("PostgreSQL RLS integration test")
        with connection.cursor() as cursor:
            cursor.execute("SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname = current_user")
            if cursor.fetchone()[0]:
                self.skipTest("RLS must be tested with a non-bypass application role")

        _, _, _, task = self.tree_task("RLS task")
        row = StrategicCommitment.objects.create(
            workspace=self.workspace,
            date=self.day,
            task=task,
            source="daily_recommendation",
            planned_at=timezone.now(),
        )
        self.set_context(None)
        self.assertFalse(StrategicCommitment.objects.filter(pk=row.pk).exists())
        with self.assertRaises(DatabaseError):
            with transaction.atomic():
                StrategicCommitment.objects.create(
                    workspace=self.workspace,
                    date=self.day + timedelta(days=1),
                    task=task,
                    source="daily_recommendation",
                    planned_at=timezone.now(),
                )
