from datetime import datetime, time, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import DatabaseError, connection, transaction
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from accounts.models import Profile
from analytics.models import WorkspaceFeatureFlag
from calendar_sync.models import (
    CalendarConnection,
    CalendarSyncCursor,
    ExternalCalendar,
    ExternalEventShadow,
    PlannerCalendar,
)
from execution.models import FocusBlock
from graph.models import WorkItem, Workspace
from jobs.models import OutboxEvent

from .models import ScheduleProposal, SchedulingPreference, StrategicCommitment

User = get_user_model()


class ConfirmedSchedulingApiTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(username="schedule@example.test", email="schedule@example.test")
        Profile.objects.create(user=self.user, email_verified_at=timezone.now(), timezone="Asia/Tehran")
        self.client = APIClient()
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {RefreshToken.for_user(self.user).access_token}")
        self.set_context(self.user.pk)
        self.workspace = Workspace.objects.create(owner=self.user)
        self.week_start = self._upcoming_saturday()
        self.day = self.week_start
        self.zone = ZoneInfo("Asia/Tehran")
        self.objective = WorkItem.objects.create(
            workspace=self.workspace, title="هدف", okr_level=WorkItem.OKR_OBJECTIVE
        )
        self.key_result = WorkItem.objects.create(
            workspace=self.workspace, title="نتیجه", okr_level=WorkItem.OKR_KEY_RESULT, parent=self.objective
        )
        self.initiative = WorkItem.objects.create(
            workspace=self.workspace, title="ابتکار", okr_level=WorkItem.OKR_INITIATIVE, parent=self.key_result
        )
        self.task = WorkItem.objects.create(
            workspace=self.workspace,
            title="آماده‌کردن پیشنهاد فروش",
            okr_level=WorkItem.OKR_TASK,
            parent=self.initiative,
            estimated_minutes=60,
        )
        self.enable_flags()
        self.connection, self.calendar = self.connect_calendar()
        self.planner_calendar = PlannerCalendar.objects.create(
            workspace=self.workspace,
            connection=self.connection,
            creation_marker="test-planner-calendar-marker",
            provider_calendar_id="planner-calendar",
            status=PlannerCalendar.STATUS_READY,
            mirror_enabled=True,
        )
        self.preferences = SchedulingPreference.objects.create(
            workspace=self.workspace,
            working_windows=[{"weekday": weekday, "start": "09:00", "end": "17:00"} for weekday in range(1, 8)],
            protected_windows=[{"weekday": self.day.isoweekday(), "start": "12:00", "end": "13:00"}],
            minimum_focus_minutes=30,
            weekly_focus_days=4,
        )
        self.add_busy_event(self.day, "09:00", "10:00")

    @staticmethod
    def _upcoming_saturday():
        today = timezone.localdate()
        current = today - timedelta(days=(today.isoweekday() - 6) % 7)
        return current + timedelta(days=7)

    @staticmethod
    def set_context(user_id=None, staff=False):
        if connection.vendor == "postgresql":
            with connection.cursor() as cursor:
                cursor.execute("SELECT set_config('app.user_id', %s, false)", [str(user_id or "")])
                cursor.execute("SELECT set_config('app.is_staff', %s, false)", ["1" if staff else "0"])

    def enable_flags(self):
        self.set_context(self.user.pk)
        for key in ("weekly_planning", "calendar_sync", "calendar_mirroring", "confirmed_scheduling"):
            WorkspaceFeatureFlag.objects.update_or_create(
                workspace=self.workspace, key=key, defaults={"enabled": True}
            )

    def connect_calendar(self):
        self.set_context(self.user.pk)
        now = timezone.now()
        connection_row = CalendarConnection.objects.create(
            workspace=self.workspace,
            provider_account_id="schedule-test@example.test",
            access_token_encrypted="ciphertext-access",
            refresh_token_encrypted="ciphertext-refresh",
            granted_scopes=["calendar.readonly", "calendar.app.created"],
            status=CalendarConnection.STATUS_CONNECTED,
            last_successful_sync_at=now,
        )
        calendar = ExternalCalendar.objects.create(
            workspace=self.workspace,
            connection=connection_row,
            provider_calendar_id="primary-test-calendar",
            summary="Personal",
            time_zone="Asia/Tehran",
            access_role="owner",
            selected=True,
            active=True,
            sync_status=ExternalCalendar.SYNC_READY,
        )
        CalendarSyncCursor.objects.create(
            external_calendar=calendar,
            sync_token="opaque-test-sync-token",
            full_sync=False,
            last_synced_at=now,
        )
        return connection_row, calendar

    def add_busy_event(self, day, start, end):
        self.set_context(self.user.pk)
        start_at = datetime.combine(day, time.fromisoformat(start), tzinfo=self.zone)
        end_at = datetime.combine(day, time.fromisoformat(end), tzinfo=self.zone)
        return ExternalEventShadow.objects.create(
            workspace=self.workspace,
            calendar=self.calendar,
            provider_event_id=f"busy-{start}-{end}",
            provider_etag="\"etag-1\"",
            start_at=start_at,
            end_at=end_at,
            all_day=False,
            busy=True,
            status=ExternalEventShadow.STATUS_ACTIVE,
            last_seen_at=timezone.now(),
        )

    def propose(self):
        return self.client.post(
            "/api/planning/schedule/proposals/",
            {"week_start": self.week_start.isoformat()},
            format="json",
        )

    def confirm(self, proposal, *, start=None, key="schedule-confirm-001", commitment_id=None):
        item = proposal.data["proposal"]["items"][0]
        data = {
            "idempotency_key": key,
            "items": [{
                "task_id": item["task_id"],
                "date": item["date"],
                "start": start or item["start"],
                "duration_minutes": item["duration_minutes"],
                **({"commitment_id": commitment_id} if commitment_id else {}),
            }],
        }
        return self.client.post(
            f"/api/planning/schedule/proposals/{proposal.data['id']}/confirm/", data, format="json"
        )

    def test_schedule_is_default_off_and_preferences_reject_overlapping_windows(self):
        for key in ("weekly_planning", "calendar_sync", "calendar_mirroring", "confirmed_scheduling"):
            WorkspaceFeatureFlag.objects.filter(workspace=self.workspace, key=key).delete()
        self.assertEqual(self.client.get("/api/planning/schedule/preferences/").status_code, 404)
        self.enable_flags()
        response = self.client.put(
            "/api/planning/schedule/preferences/",
            {
                "working_windows": [
                    {"weekday": 6, "start": "09:00", "end": "13:00"},
                    {"weekday": 6, "start": "12:00", "end": "17:00"},
                ],
                "protected_windows": [],
                "minimum_focus_minutes": 30,
                "weekly_focus_days": 4,
            },
            format="json",
        )
        self.assertEqual(response.status_code, 400, response.data)
        self.assertIn("working_windows", response.data)

    def test_proposal_respects_busy_time_protected_time_estimate_and_prefers_larger_window(self):
        response = self.propose()
        self.assertEqual(response.status_code, 201, response.data)
        item = response.data["proposal"]["items"][0]
        self.assertEqual(item["task_id"], str(self.task.pk))
        # Saturday has 10:00–12:00 and 13:00–17:00 free; the longer window wins.
        self.assertEqual(item["start"], "13:00")
        self.assertEqual(item["duration_minutes"], 60)
        self.assertEqual(response.data["proposal"]["status"], "ready")

    def test_no_capacity_is_explicit_and_does_not_create_a_commitment(self):
        self.preferences.protected_windows = [
            {"weekday": weekday, "start": "09:00", "end": "17:00"} for weekday in range(1, 8)
        ]
        self.preferences.save(update_fields=["protected_windows", "updated_at"])
        response = self.propose()
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data["proposal"]["status"], "no_capacity")
        self.assertEqual(response.data["proposal"]["items"], [])
        self.set_context(self.user.pk)
        self.assertEqual(StrategicCommitment.objects.filter(workspace=self.workspace).count(), 0)

    def test_stale_or_changed_availability_blocks_proposal_or_confirmation(self):
        cursor = self.calendar.sync_cursor
        cursor.last_synced_at = timezone.now() - timedelta(days=2)
        cursor.save(update_fields=["last_synced_at", "updated_at"])
        stale = self.propose()
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(stale.data["code"], "calendar_availability_stale")
        self.set_context(self.user.pk)
        cursor.last_synced_at = timezone.now()
        cursor.save(update_fields=["last_synced_at", "updated_at"])

        proposal = self.propose()
        self.assertEqual(proposal.status_code, 201, proposal.data)
        self.add_busy_event(self.day, "10:00", "11:00")
        conflict = self.confirm(proposal)
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual(conflict.data["code"], "schedule_inputs_changed")
        self.assertEqual(StrategicCommitment.objects.filter(workspace=self.workspace).count(), 0)

    def test_confirm_commits_once_and_keeps_provider_sync_in_transactional_outbox(self):
        proposal = self.propose()
        self.assertEqual(proposal.status_code, 201, proposal.data)
        response = self.confirm(proposal)
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data["created_count"], 1)
        self.assertEqual(response.data["items"][0]["calendar_sync"], "pending")
        self.set_context(self.user.pk)
        commitment = StrategicCommitment.objects.get(workspace=self.workspace, date=self.day)
        block = FocusBlock.objects.get(workspace=self.workspace, strategic_commitment=commitment)
        self.assertEqual(block.source, FocusBlock.SOURCE_AUTO_SCHEDULE)
        self.assertTrue(OutboxEvent.objects.filter(
            workspace=self.workspace,
            event_type="calendar_mirror_requested",
            aggregate_id=block.pk,
            status=OutboxEvent.STATUS_PENDING,
        ).exists())
        replay = self.confirm(proposal)
        self.assertEqual(replay.status_code, 201, replay.data)
        self.assertEqual(replay.data, response.data)
        self.set_context(self.user.pk)
        self.assertEqual(StrategicCommitment.objects.filter(workspace=self.workspace).count(), 1)
        self.assertEqual(FocusBlock.objects.filter(workspace=self.workspace).count(), 1)

    def test_confirm_rejects_overlap_outside_work_window_and_user_modified_task_revision(self):
        proposal = self.propose()
        overlap = self.confirm(proposal, start="09:30", key="schedule-overlap-01")
        self.assertEqual(overlap.status_code, 409)
        self.assertEqual(overlap.data["code"], "schedule_overlap")
        outside = self.confirm(proposal, start="17:00", key="schedule-outside-01")
        self.assertEqual(outside.status_code, 400)
        self.assertEqual(outside.data["code"], "schedule_outside_working_window")

        self.set_context(self.user.pk)
        self.task.title = "تغییر هم‌زمان"
        self.task.save(update_fields=["title", "updated_at"])
        stale = self.confirm(proposal, key="schedule-stale-task-01")
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(stale.data["code"], "schedule_inputs_changed")
        self.set_context(self.user.pk)
        self.assertEqual(FocusBlock.objects.filter(workspace=self.workspace).count(), 0)

    def test_proposal_and_confirmation_use_current_local_time(self):
        near_close = datetime.combine(self.day, time(16, 29, 1), tzinfo=self.zone)
        self.set_context(self.user.pk)
        self.task.estimated_minutes = 30
        self.task.save(update_fields=["estimated_minutes"])
        CalendarSyncCursor.objects.filter(external_calendar=self.calendar).update(last_synced_at=near_close)
        with patch("planning.scheduling.timezone.now", return_value=near_close):
            proposal = self.propose()
        self.assertEqual(proposal.status_code, 201, proposal.data)
        self.assertEqual(proposal.data["proposal"]["items"][0]["start"], "16:30")
        with patch("planning.scheduling.timezone.now", return_value=near_close + timedelta(minutes=2)):
            rejected = self.confirm(proposal)
        self.assertEqual(rejected.status_code, 400, rejected.data)
        self.assertEqual(rejected.data["code"], "schedule_start_in_past")
        self.set_context(self.user.pk)
        self.assertFalse(StrategicCommitment.objects.filter(workspace=self.workspace).exists())

    def test_confirmation_rejects_duplicate_days_before_writing(self):
        other = WorkItem.objects.create(
            workspace=self.workspace, title="کار دوم", okr_level=WorkItem.OKR_TASK,
            parent=self.initiative, estimated_minutes=60,
        )
        proposal = self.propose()
        self.assertEqual(proposal.status_code, 201, proposal.data)
        first = proposal.data["proposal"]["items"][0]
        other_task_id = str(other.pk if first["task_id"] == str(self.task.pk) else self.task.pk)
        data = {"idempotency_key": "duplicate-day", "items": [
            {"task_id": first["task_id"], "date": first["date"], "start": first["start"], "duration_minutes": 60},
            {"task_id": other_task_id, "date": first["date"], "start": "15:00", "duration_minutes": 60},
        ]}
        response = self.client.post(
            f"/api/planning/schedule/proposals/{proposal.data['id']}/confirm/", data, format="json"
        )
        self.assertEqual(response.status_code, 400, response.data)
        self.assertEqual(response.data["code"], "schedule_day_repeated")
        self.set_context(self.user.pk)
        self.assertFalse(StrategicCommitment.objects.filter(workspace=self.workspace).exists())

    def test_existing_commitment_is_reused_instead_of_duplicated(self):
        self.set_context(self.user.pk)
        commitment = StrategicCommitment.objects.create(
            workspace=self.workspace,
            date=self.day,
            task=self.task,
            status=StrategicCommitment.STATUS_PLANNED,
            source=StrategicCommitment.SOURCE_WEEKLY_PLAN,
            planned_at=timezone.now(),
        )
        proposal = self.propose()
        self.assertEqual(proposal.status_code, 201, proposal.data)
        item = proposal.data["proposal"]["items"][0]
        self.assertEqual(item["commitment_id"], str(commitment.pk))
        response = self.confirm(proposal, commitment_id=str(commitment.pk))
        self.assertEqual(response.status_code, 201, response.data)
        self.set_context(self.user.pk)
        self.assertEqual(StrategicCommitment.objects.filter(workspace=self.workspace).count(), 1)
        self.assertEqual(FocusBlock.objects.filter(workspace=self.workspace).count(), 1)


class SchedulingRlsTests(TestCase):
    def test_scheduling_preferences_and_proposals_are_tenant_isolated_on_postgres(self):
        if connection.vendor != "postgresql":
            self.skipTest("PostgreSQL RLS integration test")
        with connection.cursor() as cursor:
            cursor.execute("SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname = current_user")
            if cursor.fetchone()[0]:
                self.skipTest("RLS must be tested with a non-bypass application role")
            cursor.execute("SELECT set_config('app.is_staff', '1', true)")
        user = User.objects.create_user(username="schedule-rls@example.test", email="schedule-rls@example.test")
        Profile.objects.create(user=user, email_verified_at=timezone.now())
        workspace = Workspace.objects.create(owner=user)
        with connection.cursor() as cursor:
            cursor.execute("SELECT set_config('app.user_id', %s, true)", [str(user.pk)])
            cursor.execute("SELECT set_config('app.is_staff', '0', true)")
        preference = SchedulingPreference.objects.create(workspace=workspace)
        proposal = ScheduleProposal.objects.create(
            workspace=workspace,
            week_start=timezone.localdate(),
            timezone_name="Asia/Tehran",
            availability_fingerprint="0" * 64,
            expires_at=timezone.now() + timedelta(minutes=30),
        )
        with connection.cursor() as cursor:
            cursor.execute("SELECT set_config('app.user_id', '', true)")
            cursor.execute("SELECT set_config('app.is_staff', '0', true)")
        self.assertFalse(SchedulingPreference.objects.filter(pk=preference.pk).exists())
        self.assertFalse(ScheduleProposal.objects.filter(pk=proposal.pk).exists())
        with self.assertRaises(DatabaseError):
            with transaction.atomic():
                ScheduleProposal.objects.create(
                    workspace=workspace,
                    week_start=timezone.localdate(),
                    timezone_name="Asia/Tehran",
                    availability_fingerprint="1" * 64,
                    expires_at=timezone.now() + timedelta(minutes=30),
                )
