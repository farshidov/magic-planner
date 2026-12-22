from __future__ import annotations

import time
import uuid
from datetime import timedelta
from urllib.parse import parse_qs, urlsplit
from unittest.mock import Mock, patch

from cryptography.fernet import Fernet
from workgraph.testing import bind_fixture_owner
from django.contrib.auth import get_user_model
from django.db import DatabaseError, connection, transaction
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from analytics.models import WorkspaceFeatureFlag
from execution.models import FocusBlock
from execution.models import WorkItem
from graph.models import Workspace
from jobs.models import OutboxEvent

from .crypto import decrypt_token, encrypt_token
from .models import (
    CalendarConnection,
    CalendarOAuthState,
    CalendarSyncCursor,
    ExternalCalendar,
    ExternalEventShadow,
    CalendarReconciliationCase,
    CalendarWatchChannel,
    FocusBlockCalendarLink,
    PlannerCalendar,
)
from .oauth import READ_SCOPES, STATE_COOKIE
from .services import _event_datetime, _timezone_for_calendar, merged_busy_periods, queue_calendar_sync, refresh_calendar_list, sync_one_calendar


def provider_response(payload, status=200):
    item = Mock()
    item.status_code = status
    item.json.return_value = payload
    return item


class CalendarTenantAPIClient(APIClient):
    """Keep direct ORM assertions scoped after the tenant middleware resets GUCs."""

    def request(self, **kwargs):
        response = super().request(**kwargs)
        if connection.vendor == "postgresql":
            user = getattr(getattr(response, "wsgi_request", None), "_workgraph_user", None)
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT set_config('app.user_id', %s, false)",
                    [str(user.pk) if user and user.is_authenticated else ""],
                )
                cursor.execute("SELECT set_config('app.is_staff', '0', false)")
        return response


class CalendarSyncTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.user = User.objects.create_user(
            username="calendar-user", email="calendar@example.test", password="safe-password-8872"
        )
        bind_fixture_owner(self.user)
        self.workspace, _ = Workspace.objects.get_or_create(owner=self.user)
        self.flag, _ = WorkspaceFeatureFlag.objects.update_or_create(
            workspace=self.workspace, key="calendar_sync", defaults={"enabled": True}
        )
        self.client = CalendarTenantAPIClient()
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {RefreshToken.for_user(self.user).access_token}"
        )
        self.encryption_key = Fernet.generate_key().decode("ascii")
        self.settings = {
            "GOOGLE_OAUTH_CLIENT_ID": "test-client.apps.googleusercontent.com",
            "GOOGLE_OAUTH_CLIENT_SECRET": "not-a-real-secret",
            "GOOGLE_REDIRECT_URI": "https://planner.example.test/api/calendar/google/callback/",
            "CALENDAR_TOKEN_ENCRYPTION_KEY": self.encryption_key,
            "CALENDAR_COOKIE_SECURE": True,
            "DEBUG": True,
        }

    @override_settings(CALENDAR_TOKEN_ENCRYPTION_KEY=Fernet.generate_key().decode("ascii"))
    def test_tokens_are_authenticated_ciphertext_at_rest(self):
        raw = "refresh-secret-that-must-not-be-stored"
        encrypted = encrypt_token(raw)
        self.assertNotEqual(encrypted, raw)
        self.assertNotIn(raw, encrypted)
        self.assertEqual(decrypt_token(encrypted), raw)

    def test_calendar_routes_fail_closed_when_flag_is_off(self):
        self.flag.enabled = False
        self.flag.save(update_fields=["enabled"])
        response = self.client.post("/api/calendar/google/connect/")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.data["code"], "feature_unavailable")

    def test_oauth_uses_pkce_minimal_read_scopes_and_browser_bound_state(self):
        with override_settings(**self.settings):
            response = self.client.post("/api/calendar/google/connect/")
            self.assertEqual(response.status_code, 200)
            url = response.data["authorization_url"]
            params = parse_qs(urlsplit(url).query)
            self.assertEqual(params["code_challenge_method"], ["S256"])
            self.assertEqual(set(params["scope"][0].split()), set(READ_SCOPES))
            self.assertEqual(params["access_type"], ["offline"])
            self.assertEqual(params["include_granted_scopes"], ["true"])
            self.assertIn(STATE_COOKIE, response.cookies)
            cookie = response.cookies[STATE_COOKIE]
            self.assertTrue(cookie["httponly"])
            self.assertEqual(cookie["samesite"], "Lax")
            self.assertTrue(cookie["secure"])
            state_param = params["state"][0]
            oauth_state = CalendarOAuthState.objects.get()
            self.assertNotEqual(oauth_state.state_digest, state_param)
            self.assertNotIn(params["code_challenge"][0], oauth_state.code_verifier_encrypted)
            self.assertIsNone(oauth_state.consumed_at)

            signed_payload = __import__("django.core.signing", fromlist=["loads"]).loads(
                state_param, salt="calendar-sync.google-oauth.v1"
            )
            mock_tokens = {
                "access_token": "access-token-private",
                "refresh_token": "refresh-token-private",
                "expires_in": 3600,
                "scope": " ".join(READ_SCOPES),
                "id_token": "opaque-id-token",
            }
            with (
                patch("calendar_sync.oauth.requests.post", return_value=provider_response(mock_tokens)) as token_call,
                patch("calendar_sync.oauth.requests.get", return_value=provider_response({
                    "aud": self.settings["GOOGLE_OAUTH_CLIENT_ID"],
                    "iss": "https://accounts.google.com",
                    "exp": str(int(time.time()) + 3600),
                    "nonce": signed_payload["nonce"],
                    "sub": "google-subject-test",
                })),
                patch("calendar_sync.google.GoogleCalendarClient.list_calendars", return_value=[
                    {"id": "primary", "summary": "Personal", "timeZone": "Asia/Tehran", "accessRole": "owner"},
                    {"id": "busy-calendar", "summary": "Work", "timeZone": "Asia/Tehran", "accessRole": "reader"},
                ]),
            ):
                callback = self.client.get(
                    "/api/calendar/google/callback/", {"state": state_param, "code": "one-time-code"}
                )
            self.assertEqual(callback.status_code, 302)
            self.assertIn("calendar=connected", callback["Location"])
            self.assertEqual(token_call.call_args.kwargs["data"]["code_verifier"].count("."), 0)
            saved = CalendarConnection.objects.get(workspace=self.workspace)
            self.assertEqual(saved.provider_account_id, "google-subject-test")
            self.assertEqual(decrypt_token(saved.access_token_encrypted), "access-token-private")
            self.assertEqual(decrypt_token(saved.refresh_token_encrypted), "refresh-token-private")
            self.assertNotIn("refresh-token-private", saved.refresh_token_encrypted)
            self.assertEqual(ExternalCalendar.objects.count(), 2)
            self.assertEqual(CalendarSyncCursor.objects.count(), 2)
            self.assertTrue(CalendarOAuthState.objects.get().consumed_at)

    def test_oauth_callback_respects_flag_revocation_before_token_exchange(self):
        with override_settings(**self.settings):
            response = self.client.post("/api/calendar/google/connect/")
            params = parse_qs(urlsplit(response.data["authorization_url"]).query)
            self.flag.enabled = False
            self.flag.save(update_fields=["enabled"])
            with patch("calendar_sync.oauth.requests.post") as exchange:
                callback = self.client.get(
                    "/api/calendar/google/callback/",
                    {"state": params["state"][0], "code": "one-time-code"},
                )
            self.assertIn("calendar=feature_disabled", callback["Location"])
            exchange.assert_not_called()
            self.assertFalse(CalendarConnection.objects.exists())

    def test_oauth_callback_rejects_state_without_browser_cookie_before_exchange(self):
        with override_settings(**self.settings):
            start = self.client.post("/api/calendar/google/connect/")
            params = parse_qs(urlsplit(start.data["authorization_url"]).query)
            state = params["state"][0]
            self.client.cookies[STATE_COOKIE] = "wrong-browser"
            with patch("calendar_sync.oauth.requests.post") as exchange:
                result = self.client.get("/api/calendar/google/callback/", {"state": state, "code": "x"})
            self.assertEqual(result.status_code, 302)
            self.assertIn("calendar=state_invalid", result["Location"])
            exchange.assert_not_called()

    def test_calendar_list_refresh_is_complete_before_removed_calendars_are_disabled(self):
        with override_settings(**self.settings):
            connection = self.make_connection()
            primary = ExternalCalendar.objects.create(
                workspace=self.workspace, connection=connection, provider_calendar_id="primary",
                summary="Old", selected=True,
            )
            CalendarSyncCursor.objects.create(external_calendar=primary)
            with patch("calendar_sync.services._provider_calendar_items", side_effect=RuntimeError("temporary")):
                with self.assertRaises(RuntimeError):
                    refresh_calendar_list(
                        connection_id=connection.pk, workspace_id=self.workspace.pk, user_id=self.user.pk
                    )
            primary.refresh_from_db()
            self.assertTrue(primary.active)
            self.assertTrue(primary.selected)
            with patch("calendar_sync.services._provider_calendar_items", return_value=[
                {"id": "primary", "summary": "Renamed", "timeZone": "Europe/London", "accessRole": "owner"},
                {"id": "new", "summary": "New", "timeZone": "UTC", "accessRole": "reader"},
            ]):
                count = refresh_calendar_list(
                    connection_id=connection.pk, workspace_id=self.workspace.pk, user_id=self.user.pk
                )
            self.assertEqual(count, 2)
            primary.refresh_from_db()
            self.assertTrue(primary.active)
            self.assertTrue(primary.selected)
            self.assertEqual(primary.summary, "Renamed")
            self.assertTrue(ExternalCalendar.objects.get(provider_calendar_id="new").active)

    def test_sync_requests_reuse_one_durable_outbox_row_per_calendar(self):
        with override_settings(**self.settings):
            connection = self.make_connection()
            calendar = ExternalCalendar.objects.create(
                workspace=self.workspace, connection=connection, provider_calendar_id="primary",
                selected=True,
            )
            first = queue_calendar_sync(calendar, user_id=self.user.pk)
            duplicate = queue_calendar_sync(calendar, user_id=self.user.pk)
            self.assertEqual(first.pk, duplicate.pk)
            self.assertEqual(OutboxEvent.objects.filter(event_type="calendar_sync_requested").count(), 1)
            first.status = OutboxEvent.STATUS_CONSUMED
            first.consumed_at = timezone.now()
            first.save(update_fields=["status", "consumed_at"])
            restarted = queue_calendar_sync(calendar, user_id=self.user.pk)
            self.assertEqual(restarted.pk, first.pk)
            self.assertEqual(restarted.status, OutboxEvent.STATUS_PENDING)
            self.assertIsNone(restarted.consumed_at)

    def test_full_sync_paginates_and_stores_only_busy_times(self):
        with override_settings(**self.settings):
            connection = self.make_connection()
            calendar, _ = ExternalCalendar.objects.get_or_create(
                workspace=self.workspace,
                connection=connection,
                provider_calendar_id="primary",
                defaults={"summary": "Private calendar", "selected": True},
            )
            calendar.selected = True
            calendar.save(update_fields=["selected"])
            cursor, _ = CalendarSyncCursor.objects.get_or_create(external_calendar=calendar)
            now = timezone.now()
            today = timezone.localdate()
            page1 = {
                "items": [
                    {
                        "id": "event-busy", "etag": "v1", "summary": "Sensitive title",
                        "start": {"dateTime": (now + timedelta(hours=2)).isoformat()},
                        "end": {"dateTime": (now + timedelta(hours=3)).isoformat()},
                    },
                    {
                        "id": "all-day-transparent", "etag": "v1", "summary": "Private",
                        "transparency": "transparent",
                        "start": {"date": today.isoformat()},
                        "end": {"date": (today + timedelta(days=1)).isoformat()},
                    },
                ],
                "nextPageToken": "page-2",
            }
            page2 = {
                "items": [{
                    "id": "recurring-instance_20260927T120000Z", "etag": "v3",
                    "start": {"dateTime": (now + timedelta(days=1, hours=2)).isoformat()},
                    "end": {"dateTime": (now + timedelta(days=1, hours=3)).isoformat()},
                }],
                "nextSyncToken": "sync-token-2",
            }
            fake_client = Mock()
            fake_client.list_events.side_effect = [page1, page2]
            with patch("calendar_sync.services.GoogleCalendarClient", return_value=fake_client):
                count = sync_one_calendar(
                    calendar_id=calendar.pk,
                    workspace_id=self.workspace.pk,
                    user_id=self.user.pk,
                )
            self.assertEqual(count, 3)
            cursor.refresh_from_db()
            self.assertEqual(cursor.sync_token, "sync-token-2")
            self.assertFalse(cursor.full_sync)
            self.assertEqual(cursor.page_token, "")
            self.assertIsNone(cursor.lease_until)
            self.assertEqual(fake_client.list_events.call_count, 2)
            first_params = fake_client.list_events.call_args_list[0].kwargs["params"]
            second_params = fake_client.list_events.call_args_list[1].kwargs["params"]
            self.assertIn("timeMin", first_params)
            self.assertNotIn("syncToken", first_params)
            self.assertEqual(second_params["pageToken"], "page-2")
            self.assertEqual(first_params["singleEvents"], "true")
            self.assertEqual(first_params["showDeleted"], "true")
            rows = {row.provider_event_id: row for row in ExternalEventShadow.objects.filter(calendar=calendar)}
            self.assertEqual(len(rows), 3)
            self.assertTrue(rows["event-busy"].busy)
            self.assertTrue(rows["all-day-transparent"].all_day)
            self.assertFalse(rows["all-day-transparent"].busy)
            self.assertNotIn("Sensitive title", str(rows["event-busy"].__dict__))
            self.assertFalse(hasattr(rows["event-busy"], "summary"))

    def test_all_day_boundaries_use_calendar_timezone_across_dst(self):
        with override_settings(**self.settings):
            connection = self.make_connection()
            calendar = ExternalCalendar.objects.create(
                workspace=self.workspace,
                connection=connection,
                provider_calendar_id="berlin",
                time_zone="Europe/Berlin",
            )
            zone = _timezone_for_calendar(calendar)
            start, start_all_day = _event_datetime({"date": "2026-10-25"}, zone=zone)
            end, end_all_day = _event_datetime({"date": "2026-10-26"}, zone=zone)
            self.assertTrue(start_all_day and end_all_day)
            self.assertEqual(start.isoformat(), "2026-10-24T22:00:00+00:00")
            self.assertEqual(end.isoformat(), "2026-10-25T23:00:00+00:00")
            self.assertEqual(end - start, timedelta(hours=25))

    def test_revoked_google_grant_requires_reauthorization(self):
        with override_settings(**self.settings):
            connection = self.make_connection()
            connection.token_expires_at = timezone.now() - timedelta(seconds=1)
            connection.save(update_fields=["token_expires_at"])
            response = provider_response({"error": "invalid_grant"}, status=400)
            from .google import CalendarProviderError, GoogleCalendarClient

            with patch("calendar_sync.google.requests.post", return_value=response):
                with self.assertRaises(CalendarProviderError) as caught:
                    GoogleCalendarClient(connection).list_calendars()
            self.assertEqual(caught.exception.code, "reauthorization_required")
            connection.refresh_from_db()
            self.assertEqual(connection.status, CalendarConnection.STATUS_NEEDS_REAUTH)

    def test_rejected_unexpired_google_token_is_replaced_and_retried(self):
        from .google import CalendarProviderError, GoogleCalendarClient

        with override_settings(**self.settings):
            connection = self.make_connection()
            old_token = decrypt_token(connection.access_token_encrypted)
            response = provider_response({"access_token": "replacement", "expires_in": 3600})
            with (
                patch("calendar_sync.google.requests.post", return_value=response),
                patch("calendar_sync.google._request_json", side_effect=[
                    CalendarProviderError("http_401", 401), {"items": []},
                ]) as requests,
            ):
                self.assertEqual(GoogleCalendarClient(connection).list_calendars(), [])
            self.assertEqual([call.kwargs["access_token"] for call in requests.call_args_list], [old_token, "replacement"])
            connection.refresh_from_db()
            self.assertEqual(decrypt_token(connection.access_token_encrypted), "replacement")

    def test_invalid_grant_from_stale_refresh_cannot_invalidate_concurrent_replacement(self):
        from .google import CalendarProviderError, GoogleCalendarClient

        with override_settings(**self.settings):
            connection = self.make_connection()

            def concurrently_replace(*args, **kwargs):
                CalendarConnection.objects.filter(pk=connection.pk).update(
                    access_token_encrypted=encrypt_token("newer-access"),
                    refresh_token_encrypted=encrypt_token("newer-refresh"),
                )
                return provider_response({"error": "invalid_grant"}, status=400)

            with (
                patch("calendar_sync.google.requests.post", side_effect=concurrently_replace),
                patch("calendar_sync.google._request_json", side_effect=[
                    CalendarProviderError("http_401", 401), {"items": []},
                ]) as requests,
            ):
                self.assertEqual(GoogleCalendarClient(connection).list_calendars(), [])
            self.assertEqual(requests.call_args.kwargs["access_token"], "newer-access")
            connection.refresh_from_db()
            self.assertEqual(connection.status, CalendarConnection.STATUS_CONNECTED)
            self.assertEqual(decrypt_token(connection.refresh_token_encrypted), "newer-refresh")

    def test_calendar_rate_limits_are_retryable_without_provider_body_leakage(self):
        with override_settings(**self.settings):
            connection = self.make_connection()
            response = provider_response({
                "error": {"errors": [{"reason": "userRateLimitExceeded"}]}
            }, status=429)
            from .google import CalendarProviderError, GoogleCalendarClient

            with patch("calendar_sync.google.requests.request", return_value=response):
                with self.assertRaises(CalendarProviderError) as caught:
                    GoogleCalendarClient(connection).list_calendars()
            self.assertEqual(caught.exception.code, "userRateLimitExceeded")
            self.assertTrue(caught.exception.retryable)
            self.assertNotIn("errors", caught.exception.code)

    def test_expired_sync_token_resets_to_bounded_full_sync_and_keeps_old_state_until_success(self):
        with override_settings(**self.settings):
            connection = self.make_connection()
            calendar = ExternalCalendar.objects.create(
                workspace=self.workspace, connection=connection, provider_calendar_id="primary",
                summary="Calendar", selected=True,
            )
            cursor = CalendarSyncCursor.objects.create(
                external_calendar=calendar, sync_token="expired-token", full_sync=False
            )
            old = ExternalEventShadow.objects.create(
                workspace=self.workspace, calendar=calendar, provider_event_id="old-event",
                start_at=timezone.now() + timedelta(hours=1), end_at=timezone.now() + timedelta(hours=2),
                busy=True, last_seen_at=timezone.now(),
            )
            now = timezone.now()
            fake_client = Mock()
            fake_client.list_events.side_effect = [
                __import__("calendar_sync.google", fromlist=["CalendarProviderError"]).CalendarProviderError(
                    "sync_token_expired", 410
                ),
                {"items": [{
                    "id": "new-event", "etag": "n1",
                    "start": {"dateTime": (now + timedelta(hours=4)).isoformat()},
                    "end": {"dateTime": (now + timedelta(hours=5)).isoformat()},
                }], "nextSyncToken": "fresh-token"},
            ]
            with patch("calendar_sync.services.GoogleCalendarClient", return_value=fake_client):
                count = sync_one_calendar(calendar_id=calendar.pk, workspace_id=self.workspace.pk, user_id=self.user.pk)
            self.assertEqual(count, 1)
            cursor.refresh_from_db()
            old.refresh_from_db()
            self.assertEqual(cursor.sync_token, "fresh-token")
            self.assertEqual(old.status, ExternalEventShadow.STATUS_OUT_OF_HORIZON)
            self.assertFalse(old.busy)
            full_params = fake_client.list_events.call_args_list[1].kwargs["params"]
            self.assertIn("timeMin", full_params)
            self.assertNotIn("syncToken", full_params)

    def test_availability_merges_periods_without_exposing_event_details(self):
        with override_settings(**self.settings):
            connection = self.make_connection()
            calendar = ExternalCalendar.objects.create(
                workspace=self.workspace, connection=connection, provider_calendar_id="primary",
                summary="Private calendar", selected=True,
            )
            start = timezone.now().replace(second=0, microsecond=0)
            ExternalEventShadow.objects.create(
                workspace=self.workspace, calendar=calendar, provider_event_id="a",
                start_at=start, end_at=start + timedelta(hours=1), busy=True, last_seen_at=start,
            )
            ExternalEventShadow.objects.create(
                workspace=self.workspace, calendar=calendar, provider_event_id="b",
                start_at=start + timedelta(minutes=30), end_at=start + timedelta(hours=2), busy=True, last_seen_at=start,
            )
            ExternalEventShadow.objects.create(
                workspace=self.workspace, calendar=calendar, provider_event_id="transparent",
                start_at=start, end_at=start + timedelta(hours=3), busy=False, last_seen_at=start,
            )
            merged = merged_busy_periods(
                workspace=self.workspace, start_at=start, end_at=start + timedelta(days=1)
            )
            self.assertEqual(len(merged), 1)
            self.assertEqual(merged[0]["start"], start.isoformat())
            self.assertEqual(merged[0]["end"], (start + timedelta(hours=2)).isoformat())
            self.assertNotIn("id", merged[0])
            self.assertNotIn("title", merged[0])

    def test_availability_is_not_reported_ready_until_every_selected_calendar_is_fresh(self):
        with override_settings(**self.settings):
            connection = self.make_connection()
            calendar = ExternalCalendar.objects.create(
                workspace=self.workspace, connection=connection, provider_calendar_id="primary",
                selected=True,
            )
            cursor = CalendarSyncCursor.objects.create(
                external_calendar=calendar, last_synced_at=timezone.now() - timedelta(hours=1)
            )
            calendar.sync_status = ExternalCalendar.SYNC_READY
            calendar.save(update_fields=["sync_status"])
            start = timezone.now().replace(microsecond=0)
            ExternalEventShadow.objects.create(
                workspace=self.workspace, calendar=calendar, provider_event_id="busy-event",
                start_at=start, end_at=start + timedelta(minutes=30), busy=True, last_seen_at=start,
            )
            response = self.client.get("/api/calendar/availability/", {
                "start": start.isoformat(), "end": (start + timedelta(hours=1)).isoformat(),
            })
            self.assertEqual(response.status_code, 200)
            self.assertFalse(response.data["availability_ready"])
            self.assertEqual(response.data["stale_calendar_count"], 1)
            self.assertEqual(response.data["busy_periods"], [])

            cursor.last_synced_at = timezone.now()
            cursor.save(update_fields=["last_synced_at"])
            response = self.client.get("/api/calendar/availability/", {
                "start": start.isoformat(), "end": (start + timedelta(hours=1)).isoformat(),
            })
            self.assertTrue(response.data["availability_ready"])
            self.assertEqual(len(response.data["busy_periods"]), 1)

    def test_availability_endpoint_rejects_beyond_configured_horizon(self):
        with override_settings(**self.settings):
            start = (timezone.now() + timedelta(days=400)).isoformat()
            end = (timezone.now() + timedelta(days=401)).isoformat()
            result = self.client.get("/api/calendar/availability/", {"start": start, "end": end})
            self.assertEqual(result.status_code, 400)
            self.assertEqual(result.data["code"], "availability_out_of_range")

    def test_disconnect_erases_local_tokens_and_cached_calendar_data_even_if_revoke_fails(self):
        with override_settings(**self.settings):
            connection = self.make_connection()
            calendar = ExternalCalendar.objects.create(
                workspace=self.workspace, connection=connection, provider_calendar_id="primary",
                summary="Calendar", selected=True,
            )
            CalendarSyncCursor.objects.create(external_calendar=calendar)
            ExternalEventShadow.objects.create(
                workspace=self.workspace, calendar=calendar, provider_event_id="e",
                start_at=timezone.now(), end_at=timezone.now() + timedelta(hours=1),
                busy=True, last_seen_at=timezone.now(),
            )
            with patch("calendar_sync.google.GoogleCalendarClient.revoke", side_effect=RuntimeError("offline")):
                result = self.client.post("/api/calendar/google/disconnect/")
            self.assertEqual(result.status_code, 200)
            self.assertTrue(result.data["disconnected"])
            self.assertFalse(CalendarConnection.objects.filter(pk=connection.pk).exists())
            self.assertFalse(ExternalCalendar.objects.exists())
            self.assertFalse(ExternalEventShadow.objects.exists())

    def make_connection(self):
        return CalendarConnection.objects.create(
            workspace=self.workspace,
            provider_account_id="google-subject-test",
            access_token_encrypted=encrypt_token("access-token"),
            refresh_token_encrypted=encrypt_token("refresh-token"),
            token_expires_at=timezone.now() + timedelta(hours=1),
            granted_scopes=list(READ_SCOPES),
        )


class CalendarSyncRlsTests(TestCase):
    def test_calendar_tables_obey_force_rls_for_non_bypass_role(self):
        if connection.vendor != "postgresql":
            self.skipTest("PostgreSQL FORCE RLS integration test")
        with connection.cursor() as cursor:
            cursor.execute("SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname = current_user")
            if cursor.fetchone()[0]:
                self.skipTest("RLS must run with a non-bypass application role")

        User = get_user_model()
        user = User.objects.create_user(username="calendar-rls@example.test", email="calendar-rls@example.test")
        with connection.cursor() as cursor:
            cursor.execute("SELECT set_config('app.is_staff', '1', true)")
        bind_fixture_owner(user)
        workspace = Workspace.objects.create(owner=user)
        now = timezone.now()
        with connection.cursor() as cursor:
            cursor.execute("SELECT set_config('app.user_id', %s, true)", [str(user.pk)])
            cursor.execute("SELECT set_config('app.is_staff', '0', true)")
        calendar_connection = CalendarConnection.objects.create(
            workspace=workspace,
            provider_account_id="subject-private",
            access_token_encrypted="access-ciphertext",
            refresh_token_encrypted="refresh-ciphertext",
        )
        calendar = ExternalCalendar.objects.create(
            workspace=workspace,
            connection=calendar_connection,
            provider_calendar_id="provider-id-private",
            selected=True,
        )
        cursor_row = CalendarSyncCursor.objects.create(external_calendar=calendar)
        event = ExternalEventShadow.objects.create(
            workspace=workspace,
            calendar=calendar,
            provider_event_id="event-private",
            start_at=now,
            end_at=now + timedelta(hours=1),
            last_seen_at=now,
        )
        state = CalendarOAuthState.objects.create(
            workspace=workspace,
            user=user,
            state_digest="a" * 64,
            browser_cookie_digest="b" * 64,
            nonce_digest="c" * 64,
            code_verifier_encrypted="encrypted-verifier",
            expires_at=now + timedelta(minutes=5),
        )
        initiative = WorkItem.objects.create(
            workspace=workspace, title="Initiative", okr_level=WorkItem.OKR_INITIATIVE
        )
        task = WorkItem.objects.create(
            workspace=workspace, title="Task", parent=initiative, okr_level=WorkItem.OKR_TASK
        )
        block = FocusBlock.objects.create(
            workspace=workspace,
            task=task,
            scheduled_start=now,
            scheduled_end=now + timedelta(hours=1),
            timezone_name="UTC",
        )
        planner_calendar = PlannerCalendar.objects.create(
            workspace=workspace,
            connection=calendar_connection,
            creation_marker="d" * 48,
            provider_calendar_id="planner-calendar-private",
            status=PlannerCalendar.STATUS_READY,
            mirror_enabled=True,
        )
        block_link = FocusBlockCalendarLink.objects.create(
            workspace=workspace,
            planner_calendar=planner_calendar,
            focus_block=block,
            provider_event_id="planner-event-private",
        )
        watch = CalendarWatchChannel.objects.create(
            workspace=workspace,
            planner_calendar=planner_calendar,
            channel_id=uuid.uuid4(),
            channel_token_digest="e" * 64,
        )
        case = CalendarReconciliationCase.objects.create(
            workspace=workspace,
            planner_calendar=planner_calendar,
            focus_block=block,
            link=block_link,
            case_key="f" * 64,
            kind=CalendarReconciliationCase.KIND_SIMULTANEOUS_EDIT,
        )
        with connection.cursor() as cursor:
            cursor.execute("SELECT set_config('app.user_id', '', true)")
            cursor.execute("SELECT set_config('app.is_staff', '0', true)")
        self.assertFalse(CalendarConnection.objects.filter(pk=calendar_connection.pk).exists())
        self.assertFalse(ExternalCalendar.objects.filter(pk=calendar.pk).exists())
        self.assertFalse(CalendarSyncCursor.objects.filter(pk=cursor_row.pk).exists())
        self.assertFalse(ExternalEventShadow.objects.filter(pk=event.pk).exists())
        self.assertFalse(CalendarOAuthState.objects.filter(pk=state.pk).exists())
        self.assertFalse(PlannerCalendar.objects.filter(pk=planner_calendar.pk).exists())
        self.assertFalse(FocusBlockCalendarLink.objects.filter(pk=block_link.pk).exists())
        self.assertFalse(CalendarWatchChannel.objects.filter(pk=watch.pk).exists())
        self.assertFalse(CalendarReconciliationCase.objects.filter(pk=case.pk).exists())
        with self.assertRaises(DatabaseError):
            with transaction.atomic():
                CalendarConnection.objects.create(
                    workspace=workspace,
                    provider_account_id="unauthorized",
                    access_token_encrypted="x",
                    refresh_token_encrypted="x",
                )
