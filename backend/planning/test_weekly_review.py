from datetime import date, datetime, time, timedelta, timezone as dt_timezone
from unittest import skipIf
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import connection
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from accounts.models import Profile
from analytics.models import WorkspaceFeatureFlag
from execution.models import ExecutionRecord
from graph.models import WorkItem, Workspace
from planning.models import StrategicCommitment, WeeklyReview

User = get_user_model()


class WeeklyReviewTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(username="review@example.com", email="review@example.com")
        self.profile = Profile.objects.create(user=self.user, email_verified_at=timezone.now())
        self.client = APIClient()
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {RefreshToken.for_user(self.user).access_token}")
        self.set_context(self.user.pk)
        self.workspace = Workspace.objects.create(owner=self.user)
        WorkspaceFeatureFlag.objects.create(workspace=self.workspace, key="weekly_planning", enabled=True)
        self.previous_week = self.saturday(timezone.localdate()) - timedelta(days=7)

    @staticmethod
    def saturday(day):
        return day - timedelta(days=(day.weekday() - 5) % 7)

    @staticmethod
    def set_context(user_id=None, staff=False):
        if connection.vendor == "postgresql":
            with connection.cursor() as cursor:
                cursor.execute("SELECT set_config('app.user_id', %s, false)", [str(user_id or "")])
                cursor.execute("SELECT set_config('app.is_staff', %s, false)", ["1" if staff else "0"])

    def tree_task(self, title="راهبرد"):
        self.set_context(self.user.pk)
        objective = WorkItem.objects.create(workspace=self.workspace, title=f"هدف {title}", okr_level="objective")
        result = WorkItem.objects.create(workspace=self.workspace, title=f"نتیجه {title}", okr_level="key_result", parent=objective)
        initiative = WorkItem.objects.create(workspace=self.workspace, title=f"ابتکار {title}", okr_level="initiative", parent=result)
        task = WorkItem.objects.create(workspace=self.workspace, title=title, okr_level="task", parent=initiative)
        return result, task

    def commitment(self, task, *, day, status, source="weekly_plan", rescheduled_from=None):
        self.set_context(self.user.pk)
        return StrategicCommitment.objects.create(
            workspace=self.workspace,
            date=day,
            task=task,
            status=status,
            source=source,
            planned_at=timezone.now(),
            completed_at=timezone.now() if status == StrategicCommitment.STATUS_COMPLETED else None,
            rescheduled_from=rescheduled_from,
        )

    def record(self, task, *, result, day, minutes=None, duration_source=None, commitment=None, kind="checkin", corrects=None, reverses=None):
        self.set_context(self.user.pk)
        at = timezone.make_aware(datetime.combine(day, time(hour=12)))
        return ExecutionRecord.objects.create(
            workspace=self.workspace,
            task=task,
            commitment=commitment,
            actor=self.user,
            kind=kind,
            result=result,
            actual_minutes=minutes,
            duration_source=duration_source,
            reported_at=at,
            reported_on=day,
            expected_revision=at,
            resulting_revision=at,
            previous_status=WorkItem.STATUS_NOT_STARTED,
            corrects=corrects,
            reverses=reverses,
            idempotency_key=f"{task.pk}-{kind}-{day}-{ExecutionRecord.objects.count()}",
        )

    def get_review(self, week=None):
        query = f"?week_start={week.isoformat()}" if week else ""
        return self.client.get(f"/api/planning/weekly-review/{query}")

    def test_momentum_uses_commitments_excludes_cancelled_rescheduled_and_distinguishes_partly(self):
        _kr, task = self.tree_task()
        done = self.commitment(task, day=self.previous_week, status=StrategicCommitment.STATUS_COMPLETED)
        planned = self.commitment(task, day=self.previous_week + timedelta(days=1), status=StrategicCommitment.STATUS_PLANNED)
        self.commitment(task, day=self.previous_week + timedelta(days=2), status=StrategicCommitment.STATUS_CANCELLED)
        moved = self.commitment(task, day=self.previous_week + timedelta(days=3), status=StrategicCommitment.STATUS_RESCHEDULED)
        self.commitment(task, day=self.previous_week + timedelta(days=4), status=StrategicCommitment.STATUS_PLANNED, rescheduled_from=moved)
        self.record(task, result=ExecutionRecord.RESULT_PARTLY, day=self.previous_week + timedelta(days=1), commitment=planned)
        self.record(task, result=ExecutionRecord.RESULT_DONE, day=self.previous_week, commitment=done)

        response = self.get_review(self.previous_week)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["momentum"], {"completed": 1, "planned": 3, "percent": 33})
        self.assertEqual(response.data["execution"]["partly"], 1)
        self.assertEqual(response.data["execution"]["done"], 1)

    def test_zero_denominator_returns_null_percent_and_optional_reflection_only_for_mismatch(self):
        _kr, task = self.tree_task()
        response = self.get_review(self.previous_week)
        self.assertIsNone(response.data["momentum"]["percent"])
        self.assertEqual(response.data["momentum"]["planned"], 0)
        self.assertFalse(response.data["reflection"]["useful"])

        commitment = self.commitment(task, day=self.previous_week, status=StrategicCommitment.STATUS_COMPLETED)
        response = self.get_review(self.previous_week)
        self.assertTrue(response.data["reflection"]["useful"])
        self.assertIn("فعلاً عدد", response.data["reflection"]["prompt"])

    def test_effective_records_remove_corrected_and_undone_originals_and_only_count_user_time(self):
        _kr, task = self.tree_task()
        first = self.record(task, result=ExecutionRecord.RESULT_PARTLY, day=self.previous_week, minutes=45, duration_source="user_reported")
        correction = self.record(task, result=ExecutionRecord.RESULT_DONE, day=self.previous_week + timedelta(days=1), corrects=first, kind="correction")
        self.record(task, result=ExecutionRecord.RESULT_DONE, day=self.previous_week + timedelta(days=2), minutes=30, duration_source="timer")
        response = self.get_review(self.previous_week)
        self.assertEqual(response.data["execution"]["partly"], 0)
        self.assertEqual(response.data["execution"]["done"], 2)
        self.assertEqual(response.data["execution"]["confirmed_minutes"], 0)

        self.record(task, result=None, day=self.previous_week + timedelta(days=3), kind="undo", reverses=correction)
        response = self.get_review(self.previous_week)
        self.assertEqual(response.data["execution"]["done"], 1)

    def test_review_and_next_week_commitment_are_separate_and_idempotent(self):
        _kr, task = self.tree_task()
        day = timezone.localdate()
        review_body = {
            "week_start": self.previous_week.isoformat(),
            "status": "completed",
            "reflection_answer": "skip",
            "idempotency_key": "weekly-review-first",
        }
        response = self.client.post(
            "/api/planning/weekly-review/",
            review_body,
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["review"]["status"], "completed")
        self.assertEqual(response.data["reflection"]["answer"], "skip")
        self.assertEqual(len(response.data["next_week"]["days"]), 7)
        self.set_context(self.user.pk)
        self.assertFalse(StrategicCommitment.objects.filter(workspace=self.workspace, date=day).exists())

        draft = self.client.post(
            "/api/planning/weekly-adjustments/drafts/",
            {
                "week_start": self.previous_week.isoformat(),
                "adjustments": [{"date": day.isoformat(), "task_id": str(task.pk), "expected_commitment_id": None}],
                "idempotency_key": "weekly-adjustment-first",
            },
            format="json",
        )
        self.assertEqual(draft.status_code, 201, draft.data)
        applied = self.client.post(
            f"/api/drafts/{draft.data['draft_id']}/apply/",
            {"accepted": draft.data["proposal"], "idempotency_key": "weekly-adjustment-apply"},
            format="json",
        )
        self.assertEqual(applied.status_code, 200, applied.data)
        self.set_context(self.user.pk)
        self.assertTrue(StrategicCommitment.objects.filter(workspace=self.workspace, date=day, task=task, status="planned").exists())
        applied_again = self.client.post(
            f"/api/drafts/{draft.data['draft_id']}/apply/",
            {"accepted": draft.data["proposal"], "idempotency_key": "weekly-adjustment-apply"},
            format="json",
        )
        self.assertEqual(applied_again.data, applied.data)
        replay = self.client.post(
            "/api/planning/weekly-review/",
            review_body,
            format="json",
        )
        self.assertEqual(replay.status_code, 200)
        self.set_context(self.user.pk)
        self.assertEqual(StrategicCommitment.objects.filter(workspace=self.workspace, date=day).count(), 1)

    def test_weekly_review_rejects_inline_scheduling_before_any_writes(self):
        _kr, task = self.tree_task()
        valid_day = timezone.localdate()
        invalid_id = "00000000-0000-0000-0000-000000000001"
        response = self.client.post(
            "/api/planning/weekly-review/",
            {
                "week_start": self.previous_week.isoformat(),
                "status": "skipped",
                "selections": [
                    {"date": valid_day.isoformat(), "task_id": str(task.pk), "expected_commitment_id": None},
                    {"date": (valid_day + timedelta(days=1)).isoformat(), "task_id": invalid_id, "expected_commitment_id": None},
                ],
                "idempotency_key": "weekly-review-rollback",
            },
            format="json",
        )
        self.assertEqual(response.status_code, 409, response.data)
        self.assertEqual(response.data["code"], "weekly_adjustment_draft_required")
        self.set_context(self.user.pk)
        self.assertFalse(WeeklyReview.objects.filter(workspace=self.workspace, week_start=self.previous_week).exists())
        self.assertFalse(StrategicCommitment.objects.filter(workspace=self.workspace, date=valid_day).exists())

    def test_review_updates_require_current_revision_and_replay_idempotently(self):
        body = {
            "week_start": self.previous_week.isoformat(),
            "status": "skipped",
            "reflection_answer": "skip",
            "idempotency_key": "weekly-review-replay",
        }
        first = self.client.post("/api/planning/weekly-review/", body, format="json")
        replay = self.client.post("/api/planning/weekly-review/", body, format="json")
        self.assertEqual(first.status_code, 200)
        self.assertEqual(replay.status_code, 200)
        self.assertEqual(first.data["review"]["id"], replay.data["review"]["id"])

        changed_payload = {**body, "status": "completed"}
        conflict = self.client.post("/api/planning/weekly-review/", changed_payload, format="json")
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual(conflict.data["code"], "idempotency_key_reused")

        stale = self.client.post(
            "/api/planning/weekly-review/",
            {
                "week_start": self.previous_week.isoformat(),
                "status": "completed",
                "expected_updated_at": "2026-09-20T12:00:00Z",
                "idempotency_key": "weekly-review-stale",
            },
            format="json",
        )
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(stale.data["code"], "stale_revision")

    def test_week_boundary_validation_and_saved_timezone_survive_profile_change(self):
        _kr, task = self.tree_task()
        not_saturday = self.previous_week + timedelta(days=1)
        self.assertEqual(self.get_review(not_saturday).data["code"], "week_start_invalid")
        utc_at_boundary = datetime(2026, 9, 19, 1, 0, tzinfo=dt_timezone.utc)
        self.profile.timezone = "America/Los_Angeles"
        self.profile.save(update_fields=["timezone"])
        with patch("execution.services.timezone.now", return_value=utc_at_boundary):
            response = self.client.post(
                "/api/execution/checkins/",
                {
                    "task_id": str(task.pk),
                    "result": "partly",
                    "expected_updated_at": task.updated_at.isoformat(),
                    "idempotency_key": "timezone-boundary-checkin",
                },
                format="json",
            )
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data["record"]["reported_on"], "2026-09-18")

        self.set_context(self.user.pk)
        saved = WeeklyReview.objects.create(
            workspace=self.workspace,
            week_start=self.previous_week,
            timezone_name="America/Los_Angeles",
            status="skipped",
            reviewed_at=timezone.now(),
        )
        self.profile.timezone = "UTC"
        self.profile.save(update_fields=["timezone"])
        summary = self.get_review(self.previous_week).data
        self.assertEqual(summary["timezone"], saved.timezone_name)
        self.assertEqual(summary["execution"]["partly"], 0)

    @skipIf(connection.vendor != "postgresql", "FORCE RLS is PostgreSQL-specific")
    def test_weekly_review_rls_is_forced_and_hides_another_workspace(self):
        self.set_context(self.user.pk)
        WeeklyReview.objects.create(
            workspace=self.workspace,
            week_start=self.previous_week,
            timezone_name="Asia/Tehran",
            status="skipped",
            reviewed_at=timezone.now(),
        )
        other = User.objects.create_user(username="other-review@example.com", email="other-review@example.com")
        Profile.objects.create(user=other, email_verified_at=timezone.now())
        self.set_context(other.pk)
        self.assertFalse(WeeklyReview.objects.filter(workspace=self.workspace).exists())
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT relrowsecurity, relforcerowsecurity FROM pg_class WHERE relname = %s",
                ["planning_weeklyreview"],
            )
            self.assertEqual(cursor.fetchone(), (True, True))
