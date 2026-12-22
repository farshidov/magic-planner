from __future__ import annotations

import hashlib
import re
import uuid
from datetime import datetime, timedelta
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

from cryptography.fernet import Fernet
from accounts.models import Profile
from workgraph.testing import FixtureAPIClient, bind_fixture_owner
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework_simplejwt.tokens import RefreshToken

from analytics.models import WorkspaceFeatureFlag
from execution.models import ExecutionRecord, FocusBlock
from graph.models import WorkItem, Workspace
from jobs.models import OutboxEvent
from jobs.services import database_context
from planning.models import StrategicCommitment

from .crypto import encrypt_token
from .google import CalendarProviderError, GoogleCalendarClient
from .models import (
    CalendarConnection,
    CalendarReconciliationCase,
    CalendarWatchChannel,
    FocusBlockCalendarLink,
    PlannerCalendar,
)
from .mirror import (
    EVENT_BLOCK_KEY,
    EVENT_MARKER_KEY,
    EVENT_MARKER_VALUE,
    EVENT_VERSION_KEY,
    MIRROR_SCOPE,
    _apply_external_event,
    _block_event_id,
    accept_calendar_notification,
    create_planner_calendar,
    mirror_focus_block,
    ensure_calendar_watch,
    queue_focus_block_mirror,
    reconcile_planner_calendar,
    request_planner_calendar,
    resolve_reconciliation_case,
    schedule_calendar_mirror_work,
)


TEST_ENCRYPTION_KEY = Fernet.generate_key().decode("ascii")


@override_settings(CALENDAR_TOKEN_ENCRYPTION_KEY=TEST_ENCRYPTION_KEY)
class CalendarMirrorTests(TestCase):
    def setUp(self):
        user_model = get_user_model()
        self.user = user_model.objects.create_user(
            username=f"mirror-{uuid.uuid4().hex[:10]}@example.test",
            email=f"mirror-{uuid.uuid4().hex[:10]}@example.test",
        )
        Profile.objects.create(
            user=self.user,
            email_verified_at=timezone.now(),
            timezone="Asia/Tehran",
        )
        bind_fixture_owner(self.user)
        self.workspace = Workspace.objects.create(owner=self.user)
        self.set_context()
        for key in ("calendar_sync", "calendar_mirroring", "focus_blocks"):
            WorkspaceFeatureFlag.objects.update_or_create(
                workspace=self.workspace, key=key, defaults={"enabled": True}
            )
        self.connection = CalendarConnection.objects.create(
            workspace=self.workspace,
            provider_account_id="provider-user-subject",
            access_token_encrypted=encrypt_token("test-access"),
            refresh_token_encrypted=encrypt_token("test-refresh"),
            token_expires_at=timezone.now() + timedelta(hours=1),
            granted_scopes=[MIRROR_SCOPE],
        )
        self.planner_calendar = PlannerCalendar.objects.create(
            workspace=self.workspace,
            connection=self.connection,
            creation_marker="f" * 48,
            provider_calendar_id="planner-calendar-provider-id",
            status=PlannerCalendar.STATUS_READY,
            mirror_enabled=True,
        )
        self.initiative = WorkItem.objects.create(
            workspace=self.workspace, title="برنامه", okr_level=WorkItem.OKR_INITIATIVE
        )
        self.task = WorkItem.objects.create(
            workspace=self.workspace, title="نوشتن گزارش", parent=self.initiative,
            okr_level=WorkItem.OKR_TASK,
        )
        start = timezone.now() + timedelta(hours=2)
        start = start.replace(second=0, microsecond=0)
        self.block = FocusBlock.objects.create(
            workspace=self.workspace,
            task=self.task,
            scheduled_start=start,
            scheduled_end=start + timedelta(minutes=50),
            timezone_name="Asia/Tehran",
        )
        self.client = FixtureAPIClient()
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {RefreshToken.for_user(self.user).access_token}"
        )
        self.encryption_key = Fernet.generate_key().decode("ascii")

    def set_context(self):
        if connection.vendor == "postgresql":
            with connection.cursor() as cursor:
                cursor.execute("SELECT set_config('app.user_id', %s, false)", [str(self.user.pk)])
                cursor.execute("SELECT set_config('app.is_staff', '0', false)")

    def event(self, *, event_id=None, start=None, end=None, etag="etag-2", status="confirmed", block=None):
        block = block or self.block
        start = start or block.scheduled_start
        end = end or block.scheduled_end
        return {
            "id": event_id or _block_event_id(block.pk),
            "etag": etag,
            "status": status,
            "start": {"dateTime": start.isoformat(), "timeZone": block.timezone_name},
            "end": {"dateTime": end.isoformat(), "timeZone": block.timezone_name},
            "extendedProperties": {"private": {
                EVENT_MARKER_KEY: EVENT_MARKER_VALUE,
                EVENT_BLOCK_KEY: str(block.pk),
            }},
        }

    def link_for(self, event=None):
        event = event or self.event()
        return FocusBlockCalendarLink.objects.create(
            workspace=self.workspace,
            planner_calendar=self.planner_calendar,
            focus_block=self.block,
            provider_event_id=event["id"],
            provider_etag=event["etag"],
            provider_start_at=self.block.scheduled_start,
            provider_end_at=self.block.scheduled_end,
            synced_block_version=self.block.sync_version,
        )

    def test_write_oauth_uses_separate_app_created_scope_only_after_flagged_request(self):
        with override_settings(
            GOOGLE_OAUTH_CLIENT_ID="client-id",
            GOOGLE_OAUTH_CLIENT_SECRET="client-secret",
            GOOGLE_REDIRECT_URI="https://planner.example.test/api/calendar/google/callback/",
            CALENDAR_TOKEN_ENCRYPTION_KEY=self.encryption_key,
            CALENDAR_COOKIE_SECURE=True,
            DEBUG=True,
        ):
            response = self.client.post("/api/calendar/google/connect/", {"include_mirroring": True}, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        self.set_context()
        state = __import__("calendar_sync.models", fromlist=["CalendarOAuthState"]).CalendarOAuthState.objects.latest("created_at")
        self.assertIn(MIRROR_SCOPE, state.scopes)
        self.assertIn("calendar.calendarlist.readonly", state.scopes[1])

    def test_mirroring_requires_explicit_scope_and_creation_request_is_outboxed(self):
        self.connection.granted_scopes = []
        self.connection.save(update_fields=["granted_scopes", "updated_at"])
        with database_context(user_id=self.user.pk):
            with self.assertRaises(CalendarProviderError) as raised:
                request_planner_calendar(self.workspace, self.user)
        self.assertEqual(raised.exception.code, "mirror_consent_required")

        self.connection.granted_scopes = [MIRROR_SCOPE]
        self.connection.save(update_fields=["granted_scopes", "updated_at"])
        self.planner_calendar.status = PlannerCalendar.STATUS_ERROR
        self.planner_calendar.mirror_enabled = False
        self.planner_calendar.save(update_fields=["status", "mirror_enabled", "updated_at"])
        with database_context(user_id=self.user.pk):
            pending = request_planner_calendar(self.workspace, self.user)
        outbox = OutboxEvent.objects.get(
            event_type="planner_calendar_create_requested", aggregate_id=pending.pk
        )
        self.assertEqual(outbox.status, OutboxEvent.STATUS_PENDING)
        self.assertEqual(set(outbox.payload), {"workspace_id", "planner_calendar_id", "requested_by_id"})
        self.assertNotIn(self.task.title, str(outbox.payload))

    def test_uncertain_secondary_calendar_create_is_reconciled_without_second_insert(self):
        calendar = self.planner_calendar
        calendar.creation_marker = "a" * 48
        calendar.provider_calendar_id = ""
        calendar.status = PlannerCalendar.STATUS_CREATING
        calendar.creation_attempted_at = None
        calendar.mirror_enabled = False
        calendar.save()
        fake = Mock()
        fake.list_calendars.return_value = []
        fake.create_secondary_calendar.side_effect = CalendarProviderError("network_unavailable", retryable=True)
        with patch("calendar_sync.mirror.GoogleCalendarClient", return_value=fake):
            with database_context(user_id=self.user.pk):
                with self.assertRaises(CalendarProviderError):
                    create_planner_calendar(str(calendar.pk), str(self.workspace.pk))
                calendar.refresh_from_db()
                self.assertEqual(calendar.status, PlannerCalendar.STATUS_CREATION_UNKNOWN)
                self.assertIsNotNone(calendar.creation_attempted_at)
                self.assertEqual(create_planner_calendar(str(calendar.pk), str(self.workspace.pk)), "unknown")
        fake.create_secondary_calendar.assert_called_once()

    def test_existing_secondary_calendar_marker_recovers_prior_unknown_create(self):
        calendar = self.planner_calendar
        calendar.creation_marker = "b" * 48
        calendar.provider_calendar_id = ""
        calendar.status = PlannerCalendar.STATUS_CREATION_UNKNOWN
        calendar.creation_attempted_at = timezone.now()
        calendar.mirror_enabled = False
        calendar.save()
        fake = Mock()
        fake.list_calendars.return_value = [{"id": "found-calendar", "description": f"owner {calendar.creation_marker}"}]
        with patch("calendar_sync.mirror.GoogleCalendarClient", return_value=fake):
            with database_context(user_id=self.user.pk):
                self.assertEqual(create_planner_calendar(str(calendar.pk), str(self.workspace.pk)), "ready")
        calendar.refresh_from_db()
        self.assertEqual(calendar.provider_calendar_id, "found-calendar")
        self.assertTrue(calendar.mirror_enabled)
        fake.create_secondary_calendar.assert_not_called()

    def test_event_create_uses_deterministic_base32hex_id_and_recovers_before_retry(self):
        event = self.event()
        fake = Mock()
        fake.get_event.side_effect = [CalendarProviderError("http_404", 404), event]
        fake.insert_event.side_effect = CalendarProviderError("http_503", 503, retryable=True)
        with patch("calendar_sync.mirror.GoogleCalendarClient", return_value=fake):
            with database_context(user_id=self.user.pk):
                self.assertEqual(mirror_focus_block(str(self.block.pk), str(self.workspace.pk)), "created")
        link = FocusBlockCalendarLink.objects.get(focus_block=self.block)
        self.assertEqual(link.provider_event_id, f"a{self.block.pk.hex}")
        self.assertRegex(link.provider_event_id, re.compile(r"^[0-9a-v]{5,}$"))
        self.assertEqual(fake.get_event.call_count, 2)
        fake.insert_event.assert_called_once()
        self.assertEqual(fake.insert_event.call_args.args[1]["extendedProperties"]["private"][EVENT_BLOCK_KEY], str(self.block.pk))

    def test_cancellation_during_insert_keeps_the_new_generation_pending(self):
        from execution.focus_block_services import cancel_focus_block
        from .tasks import process_calendar_mirror_outbox

        event = self.event()
        fake = Mock()
        fake.get_event.side_effect = [CalendarProviderError("http_404", 404), event]

        def insert_after_cancel(*args):
            cancel_focus_block(self.workspace, self.block.pk)
            return event

        fake.insert_event.side_effect = insert_after_cancel
        row = queue_focus_block_mirror(self.block)
        args = (str(row.pk), str(self.workspace.pk), self.user.pk)

        with patch("calendar_sync.mirror.GoogleCalendarClient", return_value=fake):
            self.assertEqual(process_calendar_mirror_outbox(*args), "created")
            row.refresh_from_db()
            self.block.refresh_from_db()
            self.assertEqual(row.status, OutboxEvent.STATUS_PENDING)
            self.assertEqual(row.payload["block_version"], self.block.sync_version)
            self.assertEqual(process_calendar_mirror_outbox(*args), "deleted")

        row.refresh_from_db()
        self.assertEqual(row.status, OutboxEvent.STATUS_CONSUMED)
        self.assertEqual(FocusBlockCalendarLink.objects.get(focus_block=self.block).status, FocusBlockCalendarLink.STATUS_DISABLED)
        fake.delete_event.assert_called_once_with(self.planner_calendar.provider_calendar_id, event["id"], etag=event["etag"])

    def test_provider_reconciliation_queues_late_insert_for_cancelled_unlinked_block(self):
        from execution.focus_block_services import cancel_focus_block
        from .tasks import process_calendar_mirror_outbox

        cancel_focus_block(self.workspace, self.block.pk)
        row = OutboxEvent.objects.get(aggregate_id=self.block.pk)
        args = (str(row.pk), str(self.workspace.pk), self.user.pk)
        event = self.event()
        fake = Mock()
        fake.get_event.side_effect = [CalendarProviderError("http_404", 404), event]
        with patch("calendar_sync.mirror.GoogleCalendarClient", return_value=fake):
            self.assertEqual(process_calendar_mirror_outbox(*args), "deleted")
            self.assertFalse(FocusBlockCalendarLink.objects.exists())
            _apply_external_event(self.planner_calendar, event)
            row.refresh_from_db()
            self.assertEqual(row.status, OutboxEvent.STATUS_PENDING)
            self.assertEqual(process_calendar_mirror_outbox(*args), "deleted")
        fake.delete_event.assert_called_once()
        self.assertFalse(CalendarReconciliationCase.objects.exists())

    def test_recovers_lost_patch_response_by_matching_provider_write_version(self):
        link = self.link_for()
        before = self.event()
        self.block.scheduled_start += timedelta(hours=1)
        self.block.scheduled_end += timedelta(hours=1)
        self.block.sync_version += 1
        self.block.save()
        after = self.event(etag="etag-write")
        after["extendedProperties"]["private"][EVENT_VERSION_KEY] = str(self.block.sync_version)
        fake = Mock()
        fake.get_event.side_effect = [before, after]
        fake.patch_event.side_effect = CalendarProviderError("network_unavailable", retryable=True)
        with patch("calendar_sync.mirror.GoogleCalendarClient", return_value=fake):
            with self.assertRaises(CalendarProviderError):
                mirror_focus_block(str(self.block.pk), str(self.workspace.pk))
            self.assertEqual(mirror_focus_block(str(self.block.pk), str(self.workspace.pk)), "updated")
        link.refresh_from_db()
        self.assertEqual(link.synced_block_version, self.block.sync_version)
        self.assertEqual(link.provider_etag, "etag-write")
        fake.patch_event.assert_called_once()
        self.assertFalse(CalendarReconciliationCase.objects.exists())

    def test_unrelated_event_at_deterministic_id_is_never_claimed_or_modified(self):
        event = self.event()
        event["extendedProperties"] = {"private": {"otherApp": "owned-elsewhere"}}
        fake = Mock()
        fake.get_event.return_value = event
        with patch("calendar_sync.mirror.GoogleCalendarClient", return_value=fake):
            with database_context(user_id=self.user.pk):
                self.assertEqual(mirror_focus_block(str(self.block.pk), str(self.workspace.pk)), "ambiguous")
        self.assertFalse(FocusBlockCalendarLink.objects.exists())
        self.assertEqual(CalendarReconciliationCase.objects.filter(kind="ambiguous_link").count(), 1)
        fake.patch_event.assert_not_called()
        fake.delete_event.assert_not_called()

    def test_provider_move_is_silently_accepted_when_local_revision_is_unchanged(self):
        link = self.link_for()
        moved_start = self.block.scheduled_start + timedelta(hours=1)
        moved_end = self.block.scheduled_end + timedelta(hours=1)
        event = self.event(start=moved_start, end=moved_end, etag="moved-etag")
        with database_context(user_id=self.user.pk):
            _apply_external_event(self.planner_calendar, event)
        self.block.refresh_from_db()
        link.refresh_from_db()
        self.assertEqual(self.block.scheduled_start, moved_start)
        self.assertEqual(self.block.sync_version, 2)
        self.assertEqual(link.synced_block_version, 2)
        self.assertEqual(link.provider_etag, "moved-etag")
        self.assertFalse(CalendarReconciliationCase.objects.exists())

    def test_simultaneous_edit_is_deduplicated_and_does_not_overwrite_local_time(self):
        link = self.link_for()
        original_start = self.block.scheduled_start
        self.block.sync_version += 1
        self.block.save(update_fields=["sync_version", "updated_at"])
        event = self.event(
            start=original_start + timedelta(hours=1),
            end=self.block.scheduled_end + timedelta(hours=1),
            etag="simultaneous-etag",
        )
        with database_context(user_id=self.user.pk):
            _apply_external_event(self.planner_calendar, event)
            _apply_external_event(self.planner_calendar, event)
        self.block.refresh_from_db()
        self.assertEqual(self.block.scheduled_start, original_start)
        self.assertEqual(CalendarReconciliationCase.objects.filter(status="open").count(), 1)
        self.assertEqual(CalendarReconciliationCase.objects.get().local_block_version, self.block.sync_version)
        self.assertEqual(link.synced_block_version, 1)

    def test_external_deletion_only_unschedules_block_and_preserves_task(self):
        link = self.link_for()
        commitment = StrategicCommitment.objects.create(
            workspace=self.workspace,
            task=self.task,
            date=timezone.localdate(),
            status=StrategicCommitment.STATUS_ACTIVE,
            source=StrategicCommitment.SOURCE_DAILY_RECOMMENDATION,
            planned_at=timezone.now(),
        )
        record = ExecutionRecord.objects.create(
            workspace=self.workspace,
            task=self.task,
            commitment=commitment,
            kind=ExecutionRecord.KIND_CHECKIN,
            result=ExecutionRecord.RESULT_PARTLY,
            reported_at=timezone.now(),
            reported_on=timezone.localdate(),
            expected_revision=self.task.updated_at,
            resulting_revision=self.task.updated_at,
            previous_status=self.task.status,
            previous_commitment_status=commitment.status,
            focus_block=self.block,
            idempotency_key="mirror-delete-history",
        )
        commitment_before = (commitment.status, commitment.completed_at, commitment.updated_at)
        record_before = (record.result, record.reported_at, record.focus_block_id)
        task_status = self.task.status
        event = {"id": link.provider_event_id, "etag": "deleted-etag", "status": "cancelled"}
        with database_context(user_id=self.user.pk):
            _apply_external_event(self.planner_calendar, event)
        self.block.refresh_from_db()
        self.task.refresh_from_db()
        commitment.refresh_from_db()
        record.refresh_from_db()
        link.refresh_from_db()
        self.assertEqual(self.block.status, FocusBlock.STATUS_UNSCHEDULED)
        self.assertEqual(self.task.status, task_status)
        self.assertEqual((commitment.status, commitment.completed_at, commitment.updated_at), commitment_before)
        self.assertEqual((record.result, record.reported_at, record.focus_block_id), record_before)
        self.assertEqual(link.status, FocusBlockCalendarLink.STATUS_EXTERNAL_DELETED)

    def test_missing_linked_event_is_unscheduled_and_never_recreated(self):
        link = self.link_for()
        fake = Mock()
        fake.get_event.side_effect = CalendarProviderError("http_404", 404)
        with patch("calendar_sync.mirror.GoogleCalendarClient", return_value=fake):
            with database_context(user_id=self.user.pk):
                self.assertEqual(mirror_focus_block(str(self.block.pk), str(self.workspace.pk)), "externally_deleted")
        self.block.refresh_from_db()
        link.refresh_from_db()
        self.assertEqual(self.block.status, FocusBlock.STATUS_UNSCHEDULED)
        self.assertEqual(link.status, FocusBlockCalendarLink.STATUS_EXTERNAL_DELETED)
        fake.insert_event.assert_not_called()

    def test_user_can_resolve_simultaneous_edit_and_keep_local_with_current_etag(self):
        link = self.link_for()
        local_start = self.block.scheduled_start
        self.block.sync_version += 1
        self.block.save(update_fields=["sync_version", "updated_at"])
        remote = self.event(
            start=local_start + timedelta(hours=1),
            end=self.block.scheduled_end + timedelta(hours=1),
            etag="review-etag",
        )
        with database_context(user_id=self.user.pk):
            _apply_external_event(self.planner_calendar, remote)
        case = CalendarReconciliationCase.objects.get(status="open")
        fake = Mock()
        fake.get_event.return_value = remote
        with patch("calendar_sync.mirror.GoogleCalendarClient", return_value=fake):
            with database_context(user_id=self.user.pk):
                resolved = resolve_reconciliation_case(self.workspace, self.user, str(case.pk), "keep_local")
        self.block.refresh_from_db()
        link.refresh_from_db()
        self.assertEqual(resolved.status, CalendarReconciliationCase.STATUS_RESOLVED)
        self.assertEqual(resolved.resolution, "keep_local")
        self.assertEqual(self.block.scheduled_start, local_start)
        self.assertEqual(link.provider_etag, "review-etag")
        self.assertEqual(link.provider_start_at, datetime.fromisoformat(remote["start"]["dateTime"]))
        self.assertTrue(OutboxEvent.objects.filter(
            event_type="calendar_mirror_requested", aggregate_id=self.block.pk,
            status=OutboxEvent.STATUS_PENDING,
        ).exists())

    def test_ambiguous_valid_marker_requires_user_link_confirmation(self):
        remote = self.event(etag="ambiguous-etag")
        with database_context(user_id=self.user.pk):
            _apply_external_event(self.planner_calendar, remote)
        case = CalendarReconciliationCase.objects.get(kind="ambiguous_link")
        fake = Mock()
        fake.get_event.return_value = remote
        with patch("calendar_sync.mirror.GoogleCalendarClient", return_value=fake):
            with database_context(user_id=self.user.pk):
                resolved = resolve_reconciliation_case(self.workspace, self.user, str(case.pk), "link")
        self.assertEqual(resolved.resolution, "link")
        link = FocusBlockCalendarLink.objects.get(focus_block=self.block)
        self.assertEqual(link.provider_event_id, remote["id"])

    def test_watch_rejects_bad_secrets_and_deduplicates_out_of_order_messages(self):
        raw_token = "unpredictable-channel-secret"
        channel = CalendarWatchChannel.objects.create(
            workspace=self.workspace,
            planner_calendar=self.planner_calendar,
            channel_id=uuid.uuid4(),
            channel_token_digest=hashlib.sha256(raw_token.encode()).hexdigest(),
            resource_id="resource-123",
            last_message_number=10,
        )
        base = {
            "X-Goog-Channel-ID": str(channel.channel_id),
            "X-Goog-Channel-Token": raw_token,
            "X-Goog-Resource-ID": "resource-123",
            "X-Goog-Resource-State": "exists",
        }
        with database_context(user_id=self.user.pk):
            self.assertFalse(accept_calendar_notification({**base, "X-Goog-Channel-Token": "wrong"}))
            self.assertTrue(accept_calendar_notification({**base, "X-Goog-Message-Number": "9"}))
            self.assertFalse(OutboxEvent.objects.filter(event_type="calendar_mirror_reconcile_requested").exists())
            self.assertTrue(accept_calendar_notification({**base, "X-Goog-Message-Number": "11"}))
            self.assertTrue(accept_calendar_notification({**base, "X-Goog-Message-Number": "11"}))
        channel.refresh_from_db()
        self.assertEqual(channel.last_message_number, 11)
        self.assertEqual(OutboxEvent.objects.filter(event_type="calendar_mirror_reconcile_requested").count(), 1)

    def test_expired_incremental_cursor_restarts_full_sync_and_saves_only_new_cursor(self):
        self.planner_calendar.full_sync = False
        self.planner_calendar.sync_token = "expired-token"
        self.planner_calendar.save(update_fields=["full_sync", "sync_token", "updated_at"])
        fake = Mock()
        fake.list_events.side_effect = [
            CalendarProviderError("sync_token_expired", 410),
            {"items": [], "nextSyncToken": "fresh-token"},
        ]
        with patch("calendar_sync.mirror.GoogleCalendarClient", return_value=fake):
            with database_context(user_id=self.user.pk):
                self.assertEqual(reconcile_planner_calendar(str(self.planner_calendar.pk), str(self.workspace.pk)), 0)
        self.planner_calendar.refresh_from_db()
        self.assertEqual(self.planner_calendar.sync_token, "fresh-token")
        self.assertFalse(self.planner_calendar.full_sync)
        self.assertEqual(fake.list_events.call_args_list[0].kwargs["params"]["syncToken"], "expired-token")
        self.assertNotIn("syncToken", fake.list_events.call_args_list[1].kwargs["params"])

    def test_patch_uses_if_match_for_provider_version(self):
        with patch("calendar_sync.google._request_json", return_value={"etag": "new"}) as call:
            GoogleCalendarClient(self.connection).patch_event(
                "planner-id", "event-id", etag="etag-old", fields={"start": {"dateTime": "2026-09-27T12:00:00Z"}}
            )
        self.assertEqual(call.call_args.kwargs["headers"], {"If-Match": "etag-old"})

    @override_settings(CALENDAR_WEBHOOK_BASE_URL="https://planner.example.test")
    def test_watch_renewal_uses_new_secret_and_stops_old_channel_after_replacement(self):
        old = CalendarWatchChannel.objects.create(
            workspace=self.workspace,
            planner_calendar=self.planner_calendar,
            channel_id=uuid.uuid4(),
            channel_token_digest="c" * 64,
            resource_id="old-resource",
            expires_at=timezone.now() + timedelta(hours=1),
        )
        expiry = int((timezone.now() + timedelta(days=5)).timestamp() * 1000)
        fake = Mock()
        fake.watch_events.return_value = {"resourceId": "new-resource", "expiration": expiry}
        with patch("calendar_sync.mirror.GoogleCalendarClient", return_value=fake):
            with database_context(user_id=self.user.pk):
                self.assertEqual(ensure_calendar_watch(str(self.planner_calendar.pk), str(self.workspace.pk)), "watch_registered")
        old.refresh_from_db()
        new = CalendarWatchChannel.objects.get(planner_calendar=self.planner_calendar, active=True)
        watch_body = fake.watch_events.call_args.args[1]
        self.assertNotEqual(str(new.channel_id), str(old.channel_id))
        self.assertEqual(new.resource_id, "new-resource")
        self.assertEqual(new.channel_token_digest, hashlib.sha256(watch_body["token"].encode()).hexdigest())
        self.assertNotEqual(new.channel_token_digest, watch_body["token"])
        self.assertEqual(watch_body["address"], "https://planner.example.test/api/calendar/google/mirror/webhook/")
        self.assertFalse(old.active)
        fake.stop_watch.assert_called_once_with(str(old.channel_id), "old-resource")

    def test_focus_block_mirror_outbox_dispatches_identifier_only_worker_payload(self):
        from jobs.tasks import publish_outbox

        with database_context(user_id=self.user.pk):
            row = queue_focus_block_mirror(self.block)
        self.assertIsNotNone(row)
        self.assertNotIn(self.task.title, str(row.payload))
        with patch("calendar_sync.tasks.process_calendar_mirror_outbox.apply_async") as dispatch:
            self.assertEqual(publish_outbox(), 1)
        args = dispatch.call_args.kwargs["args"]
        self.assertEqual(args, [str(row.pk), str(self.workspace.pk), self.user.pk])

    def test_periodic_reconciliation_queues_missed_webhook_and_unsynced_blocks(self):
        with database_context(user_id=self.user.pk):
            queued = schedule_calendar_mirror_work()
        self.assertEqual(queued, 2)
        self.assertTrue(OutboxEvent.objects.filter(
            event_type="calendar_mirror_requested", aggregate_id=self.block.pk,
            status=OutboxEvent.STATUS_PENDING,
        ).exists())
        self.assertTrue(OutboxEvent.objects.filter(
            event_type="calendar_mirror_reconcile_requested", aggregate_id=self.planner_calendar.pk,
            status=OutboxEvent.STATUS_PENDING,
        ).exists())
        self.assertTrue(OutboxEvent.objects.filter(
            event_type="calendar_watch_renew_requested", aggregate_id=self.planner_calendar.pk,
            status=OutboxEvent.STATUS_PENDING,
        ).exists())

    def test_focus_block_create_and_cancel_mutations_enqueue_mirror_work(self):
        zone = ZoneInfo("Asia/Tehran")
        start = (timezone.now().astimezone(zone) + timedelta(hours=6)).replace(minute=0, second=0, microsecond=0)
        response = self.client.post("/api/focus-blocks/", {
            "task_id": str(self.task.pk),
            "scheduled_start": start.strftime("%Y-%m-%dT%H:%M"),
            "scheduled_end": (start + timedelta(minutes=45)).strftime("%Y-%m-%dT%H:%M"),
            "timezone": "Asia/Tehran",
            "idempotency_key": "mirror-block-create",
        }, format="json")
        self.assertEqual(response.status_code, 201, response.data)
        block_id = response.data["focus_block"]["id"]
        self.set_context()
        row = OutboxEvent.objects.get(event_type="calendar_mirror_requested", aggregate_id=block_id)
        self.assertEqual(row.status, OutboxEvent.STATUS_PENDING)
        self.assertNotIn(self.task.title, str(row.payload))

        cancelled = self.client.post(
            f"/api/focus-blocks/{block_id}/cancel/",
            {"idempotency_key": "mirror-block-cancel"},
            format="json",
        )
        self.assertEqual(cancelled.status_code, 200, cancelled.data)
        self.set_context()
        row.refresh_from_db()
        self.assertEqual(row.status, OutboxEvent.STATUS_PENDING)
