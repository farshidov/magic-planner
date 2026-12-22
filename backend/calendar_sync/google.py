from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import requests
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .crypto import decrypt_token, encrypt_token
from .models import CalendarConnection

GOOGLE_API = "https://www.googleapis.com/calendar/v3"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_REVOKE_URL = "https://oauth2.googleapis.com/revoke"


@dataclass
class CalendarProviderError(Exception):
    code: str
    status: int = 0
    retryable: bool = False


def _safe_error_code(response: requests.Response) -> str:
    try:
        body = response.json()
        errors = body.get("error", {}).get("errors", [])
        reason = errors[0].get("reason", "") if errors else ""
    except (ValueError, AttributeError, TypeError):
        reason = ""
    allowed = {
        "rateLimitExceeded", "userRateLimitExceeded", "backendError", "dailyLimitExceeded",
        "calendarNotFound", "forbidden", "insufficientPermissions",
    }
    return reason if reason in allowed else f"http_{response.status_code}"


def _request_json(method: str, url: str, *, access_token: str, params=None, data=None, headers=None) -> dict[str, Any]:
    request_headers = {"Authorization": f"Bearer {access_token}", "Accept": "application/json"}
    if headers:
        request_headers.update(headers)
    try:
        response = requests.request(
            method,
            url,
            params=params,
            json=data,
            headers=request_headers,
            timeout=settings.CALENDAR_HTTP_TIMEOUT_SECONDS,
        )
    except requests.RequestException as exc:
        raise CalendarProviderError("network_unavailable", retryable=True) from exc
    if response.status_code >= 400:
        code = "sync_token_expired" if response.status_code == 410 else _safe_error_code(response)
        retryable = response.status_code in {408, 429, 500, 502, 503, 504}
        raise CalendarProviderError(code, response.status_code, retryable)
    if response.status_code == 204:
        return {}
    try:
        return response.json()
    except ValueError as exc:
        raise CalendarProviderError("invalid_provider_response", response.status_code, retryable=True) from exc


def _refresh_connection(connection: CalendarConnection, rejected_token: str | None = None) -> str:
    credentials = {
        "access_token_encrypted": connection.access_token_encrypted,
        "refresh_token_encrypted": connection.refresh_token_encrypted,
    }

    def current_token(current):
        token = decrypt_token(current.access_token_encrypted)
        if (
            current.status == CalendarConnection.STATUS_CONNECTED
            and token and token != rejected_token and current.token_expires_at
            and current.token_expires_at > timezone.now() + timedelta(seconds=60)
        ):
            connection.access_token_encrypted = current.access_token_encrypted
            connection.refresh_token_encrypted = current.refresh_token_encrypted
            connection.token_expires_at = current.token_expires_at
            return token
        raise CalendarProviderError("reauthorization_required", 401)

    refresh_token = decrypt_token(connection.refresh_token_encrypted)
    if not refresh_token:
        raise CalendarProviderError("reauthorization_required", 401)
    try:
        response = requests.post(
            GOOGLE_TOKEN_URL,
            data={
                "client_id": settings.GOOGLE_OAUTH_CLIENT_ID,
                "client_secret": settings.GOOGLE_OAUTH_CLIENT_SECRET,
                "refresh_token": refresh_token,
                "grant_type": "refresh_token",
            },
            timeout=settings.CALENDAR_HTTP_TIMEOUT_SECONDS,
        )
    except requests.RequestException as exc:
        raise CalendarProviderError("network_unavailable", retryable=True) from exc
    if response.status_code >= 400:
        try:
            provider_error = response.json().get("error", "")
        except (ValueError, AttributeError):
            provider_error = ""
        if provider_error == "invalid_grant" or response.status_code == 401:
            updated = CalendarConnection.objects.filter(
                pk=connection.pk, status=CalendarConnection.STATUS_CONNECTED, **credentials,
            ).update(
                status=CalendarConnection.STATUS_NEEDS_REAUTH,
                last_error_code="reauthorization_required",
                updated_at=timezone.now(),
            )
            if not updated:
                current = CalendarConnection.objects.filter(pk=connection.pk).first()
                if current is not None:
                    return current_token(current)
            raise CalendarProviderError("reauthorization_required", 401)
        raise CalendarProviderError(
            "token_refresh_failed", response.status_code,
            response.status_code in {408, 429, 500, 502, 503, 504},
        )
    try:
        payload = response.json()
        access_token = payload["access_token"]
        expires_in = max(60, min(86400, int(payload.get("expires_in", 3600))))
    except (ValueError, KeyError, TypeError) as exc:
        raise CalendarProviderError("invalid_token_response", response.status_code) from exc

    now = timezone.now()
    with transaction.atomic():
        current = CalendarConnection.objects.select_for_update().filter(pk=connection.pk).first()
        if current is None or current.status not in {
            CalendarConnection.STATUS_CONNECTED, CalendarConnection.STATUS_NEEDS_REAUTH,
        }:
            raise CalendarProviderError("reauthorization_required", 401)
        if any(getattr(current, key) != value for key, value in credentials.items()):
            return current_token(current)
        # Never hold the row lock during the network call; only the encrypted result is persisted here.
        current.access_token_encrypted = encrypt_token(access_token)
        current.token_expires_at = now + timedelta(seconds=expires_in)
        if payload.get("refresh_token"):
            current.refresh_token_encrypted = encrypt_token(payload["refresh_token"])
        current.status = CalendarConnection.STATUS_CONNECTED
        current.last_error_code = ""
        current.save(update_fields=[
            "access_token_encrypted", "refresh_token_encrypted", "token_expires_at",
            "status", "last_error_code", "updated_at",
        ])
        connection.access_token_encrypted = current.access_token_encrypted
        connection.refresh_token_encrypted = current.refresh_token_encrypted
        connection.token_expires_at = current.token_expires_at
    return access_token


def access_token_for(connection: CalendarConnection, *, rejected_token: str | None = None) -> str:
    if (
        rejected_token is None
        and connection.token_expires_at
        and connection.token_expires_at > timezone.now() + timedelta(seconds=60)
    ):
        return decrypt_token(connection.access_token_encrypted)
    return _refresh_connection(connection, rejected_token)


class GoogleCalendarClient:
    def __init__(self, connection: CalendarConnection):
        self.connection = connection

    def request(self, method: str, path: str, *, params=None, data=None, headers=None) -> dict[str, Any]:
        token = access_token_for(self.connection)
        try:
            return _request_json(method, f"{GOOGLE_API}/{path.lstrip('/')}", access_token=token, params=params, data=data, headers=headers)
        except CalendarProviderError as exc:
            if exc.status != 401:
                raise
        token = access_token_for(self.connection, rejected_token=token)
        return _request_json(method, f"{GOOGLE_API}/{path.lstrip('/')}", access_token=token, params=params, data=data, headers=headers)

    def list_calendars(self) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        page_token = ""
        for _ in range(20):
            params = {"maxResults": 250, "showDeleted": "false"}
            if page_token:
                params["pageToken"] = page_token
            payload = self.request("GET", "users/me/calendarList", params=params)
            page_items = payload.get("items", [])
            if not isinstance(page_items, list):
                raise CalendarProviderError("invalid_provider_response")
            items.extend(page_items)
            page_token = payload.get("nextPageToken", "") or ""
            if not page_token:
                return items
        raise CalendarProviderError("provider_page_limit", retryable=True)

    def list_events(self, calendar_id: str, *, params: dict[str, Any]) -> dict[str, Any]:
        import urllib.parse

        return self.request(
            "GET",
            f"calendars/{urllib.parse.quote(calendar_id, safe='')}/events",
            params=params,
        )

    def create_secondary_calendar(self, *, summary: str, description: str) -> dict[str, Any]:
        return self.request("POST", "calendars", data={"summary": summary, "description": description})

    def get_event(self, calendar_id: str, event_id: str) -> dict[str, Any]:
        import urllib.parse

        return self.request(
            "GET",
            f"calendars/{urllib.parse.quote(calendar_id, safe='')}/events/{urllib.parse.quote(event_id, safe='')}",
        )

    def insert_event(self, calendar_id: str, event: dict[str, Any]) -> dict[str, Any]:
        import urllib.parse

        return self.request(
            "POST", f"calendars/{urllib.parse.quote(calendar_id, safe='')}/events", data=event
        )

    def patch_event(self, calendar_id: str, event_id: str, *, etag: str, fields: dict[str, Any]) -> dict[str, Any]:
        import urllib.parse

        return self.request(
            "PATCH",
            f"calendars/{urllib.parse.quote(calendar_id, safe='')}/events/{urllib.parse.quote(event_id, safe='')}",
            data=fields,
            headers={"If-Match": etag},
        )

    def delete_event(self, calendar_id: str, event_id: str, *, etag: str) -> dict[str, Any]:
        import urllib.parse

        return self.request(
            "DELETE",
            f"calendars/{urllib.parse.quote(calendar_id, safe='')}/events/{urllib.parse.quote(event_id, safe='')}",
            headers={"If-Match": etag},
        )

    def watch_events(self, calendar_id: str, channel: dict[str, Any]) -> dict[str, Any]:
        import urllib.parse

        return self.request(
            "POST",
            f"calendars/{urllib.parse.quote(calendar_id, safe='')}/events/watch",
            data=channel,
        )

    def stop_watch(self, channel_id: str, resource_id: str) -> None:
        self.request("POST", "channels/stop", data={"id": channel_id, "resourceId": resource_id})

    def revoke(self, token: str) -> None:
        try:
            response = requests.post(
                GOOGLE_REVOKE_URL,
                data={"token": token},
                timeout=settings.CALENDAR_HTTP_TIMEOUT_SECONDS,
            )
        except requests.RequestException:
            return
        # Revocation is best-effort during disconnect; local credentials are erased either way.
        if response.status_code not in {200, 400, 401}:
            return
