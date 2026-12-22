from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import secrets
import uuid
from datetime import timedelta
from urllib.parse import urlencode

import requests
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core import signing
from django.core.exceptions import ImproperlyConfigured
from django.db import transaction
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.utils import timezone
from django.views.decorators.http import require_GET

from graph.models import Workspace
from jobs.services import database_context

from .crypto import decrypt_token, encrypt_token
from .google import GOOGLE_TOKEN_URL, CalendarProviderError
from .models import CalendarConnection, CalendarOAuthState, ExternalCalendar

READ_SCOPES = (
    "openid",
    "https://www.googleapis.com/auth/calendar.calendarlist.readonly",
    "https://www.googleapis.com/auth/calendar.events.freebusy",
)
MIRROR_SCOPE = "https://www.googleapis.com/auth/calendar.app.created"
STATE_SALT = "calendar-sync.google-oauth.v1"
STATE_COOKIE = "planner_google_oauth"
FRONTEND_REDIRECT = "/?calendar="
logger = logging.getLogger(__name__)


class OAuthFlowError(Exception):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def oauth_is_configured() -> bool:
    return bool(
        settings.GOOGLE_OAUTH_CLIENT_ID
        and settings.GOOGLE_OAUTH_CLIENT_SECRET
        and settings.GOOGLE_REDIRECT_URI
        and settings.CALENDAR_TOKEN_ENCRYPTION_KEY
    )


def _ensure_oauth_configured() -> None:
    if not oauth_is_configured():
        raise ImproperlyConfigured("Google Calendar OAuth is not configured")
    if not settings.DEBUG and not settings.GOOGLE_REDIRECT_URI.startswith("https://"):
        raise ImproperlyConfigured("Production Google OAuth callback must use HTTPS")


def start_google_oauth(request, workspace: Workspace, *, include_mirroring: bool = False) -> tuple[str, str]:
    _ensure_oauth_configured()
    state_id = str(uuid.uuid4())
    browser_cookie = secrets.token_urlsafe(32)
    nonce = secrets.token_urlsafe(32)
    verifier = _b64url(secrets.token_bytes(48))
    challenge = _b64url(hashlib.sha256(verifier.encode("ascii")).digest())
    signed_state = signing.dumps(
        {"sid": state_id, "uid": int(request.user.pk), "nonce": nonce, "purpose": "calendar"},
        salt=STATE_SALT,
        compress=True,
    )
    scopes = list(READ_SCOPES)
    if include_mirroring:
        from analytics.flags import is_feature_enabled

        if not is_feature_enabled(workspace, "calendar_mirroring"):
            raise OAuthFlowError("feature_disabled")
        scopes.append(MIRROR_SCOPE)
    CalendarOAuthState.objects.create(
        id=uuid.UUID(state_id),
        workspace=workspace,
        user=request.user,
        state_digest=_digest(signed_state),
        browser_cookie_digest=_digest(browser_cookie),
        nonce_digest=_digest(nonce),
        code_verifier_encrypted=encrypt_token(verifier),
        scopes=scopes,
        expires_at=timezone.now() + timedelta(seconds=settings.CALENDAR_OAUTH_STATE_TTL_SECONDS),
    )
    params = {
        "client_id": settings.GOOGLE_OAUTH_CLIENT_ID,
        "redirect_uri": settings.GOOGLE_REDIRECT_URI,
        "response_type": "code",
        "scope": " ".join(scopes),
        "state": signed_state,
        "nonce": nonce,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "access_type": "offline",
        "include_granted_scopes": "true",
        "prompt": "consent select_account",
    }
    return f"https://accounts.google.com/o/oauth2/v2/auth?{urlencode(params)}", browser_cookie


def _consume_state(request: HttpRequest, raw_state: str) -> tuple[CalendarOAuthState, dict]:
    if not raw_state or len(raw_state) > 4096:
        raise OAuthFlowError("state_invalid")
    try:
        payload = signing.loads(
            raw_state,
            salt=STATE_SALT,
            max_age=settings.CALENDAR_OAUTH_STATE_TTL_SECONDS,
        )
        user_id = int(payload["uid"])
        state_id = payload["sid"]
        nonce = payload["nonce"]
        if payload.get("purpose") != "calendar":
            raise OAuthFlowError("state_invalid")
    except (signing.BadSignature, KeyError, TypeError, ValueError, OverflowError) as exc:
        raise OAuthFlowError("state_invalid") from exc

    browser_cookie = request.COOKIES.get(STATE_COOKIE, "")
    if not browser_cookie:
        raise OAuthFlowError("state_invalid")
    User = get_user_model()
    try:
        user = User.objects.get(pk=user_id, is_active=True)
    except User.DoesNotExist as exc:
        raise OAuthFlowError("state_invalid") from exc

    with database_context(user_id=user.pk):
        try:
            workspace = Workspace.objects.get(owner=user)
        except Workspace.DoesNotExist as exc:
            raise OAuthFlowError("state_invalid") from exc
        with transaction.atomic():
            state = CalendarOAuthState.objects.select_for_update().filter(
                pk=state_id, workspace=workspace, user=user,
            ).first()
            valid = bool(
                state
                and state.consumed_at is None
                and state.expires_at > timezone.now()
                and hmac.compare_digest(state.state_digest, _digest(raw_state))
                and hmac.compare_digest(state.browser_cookie_digest, _digest(browser_cookie))
                and hmac.compare_digest(state.nonce_digest, _digest(str(nonce)))
            )
            if not valid:
                raise OAuthFlowError("state_invalid")
            state.consumed_at = timezone.now()
            state.save(update_fields=["consumed_at"])
    return state, payload


def _exchange_code(code: str, state: CalendarOAuthState) -> dict:
    try:
        response = requests.post(
            GOOGLE_TOKEN_URL,
            data={
                "client_id": settings.GOOGLE_OAUTH_CLIENT_ID,
                "client_secret": settings.GOOGLE_OAUTH_CLIENT_SECRET,
                "code": code,
                "code_verifier": decrypt_token(state.code_verifier_encrypted),
                "grant_type": "authorization_code",
                "redirect_uri": settings.GOOGLE_REDIRECT_URI,
            },
            timeout=settings.CALENDAR_HTTP_TIMEOUT_SECONDS,
        )
    except requests.RequestException as exc:
        raise OAuthFlowError("provider_unavailable") from exc
    if response.status_code >= 400:
        raise OAuthFlowError("authorization_failed")
    try:
        payload = response.json()
    except ValueError as exc:
        raise OAuthFlowError("provider_response_invalid") from exc
    if not isinstance(payload, dict) or not payload.get("access_token") or not payload.get("id_token"):
        raise OAuthFlowError("provider_response_invalid")
    return payload


def _verify_id_token(id_token: str, nonce: str) -> dict:
    try:
        response = requests.get(
            "https://oauth2.googleapis.com/tokeninfo",
            params={"id_token": id_token},
            timeout=settings.CALENDAR_HTTP_TIMEOUT_SECONDS,
        )
    except requests.RequestException as exc:
        raise OAuthFlowError("provider_unavailable") from exc
    if response.status_code >= 400:
        raise OAuthFlowError("identity_invalid")
    try:
        payload = response.json()
        expiration = int(payload.get("exp", "0"))
    except (ValueError, TypeError, AttributeError) as exc:
        raise OAuthFlowError("identity_invalid") from exc
    if (
        payload.get("aud") != settings.GOOGLE_OAUTH_CLIENT_ID
        or payload.get("iss") not in {"accounts.google.com", "https://accounts.google.com"}
        or expiration <= int(timezone.now().timestamp())
        or not hmac.compare_digest(str(payload.get("nonce", "")), nonce)
        or not payload.get("sub")
    ):
        raise OAuthFlowError("identity_invalid")
    return payload


def complete_google_oauth(request: HttpRequest) -> HttpResponse:
    raw_state = request.GET.get("state", "")
    try:
        state, payload = _consume_state(request, raw_state)
        if request.GET.get("error"):
            return _redirect("cancelled")
        from analytics.flags import is_feature_enabled

        with database_context(user_id=state.user_id):
            if not is_feature_enabled(state.workspace, "calendar_sync"):
                return _redirect("feature_disabled")
            if MIRROR_SCOPE in state.scopes and not is_feature_enabled(state.workspace, "calendar_mirroring"):
                return _redirect("feature_disabled")
        code = request.GET.get("code", "")
        if not code or len(code) > 4096:
            return _redirect("authorization_failed")
        tokens = _exchange_code(code, state)
        identity = _verify_id_token(tokens["id_token"], payload["nonce"])
        expires_in = max(60, min(86400, int(tokens.get("expires_in", 3600))))
        scopes = tokens.get("scope", "")
        granted_scopes = sorted(set(scopes.split())) if isinstance(scopes, str) and scopes else list(state.scopes)
        if not set(state.scopes).issubset(set(granted_scopes)):
            return _redirect("insufficient_scope")
        with database_context(user_id=state.user_id):
            with transaction.atomic():
                from analytics.flags import is_feature_enabled

                if not is_feature_enabled(state.workspace, "calendar_sync"):
                    return _redirect("feature_disabled")
                if MIRROR_SCOPE in state.scopes and not is_feature_enabled(state.workspace, "calendar_mirroring"):
                    return _redirect("feature_disabled")
                existing = CalendarConnection.objects.filter(workspace=state.workspace).first()
                refresh_token = tokens.get("refresh_token", "")
                if not refresh_token and existing:
                    refresh_token = decrypt_token(existing.refresh_token_encrypted)
                if not refresh_token:
                    raise OAuthFlowError("refresh_token_missing")
                connection, created = CalendarConnection.objects.select_for_update().get_or_create(
                    workspace=state.workspace,
                    defaults={
                        "provider_account_id": str(identity["sub"]),
                        "access_token_encrypted": encrypt_token(tokens["access_token"]),
                        "refresh_token_encrypted": encrypt_token(refresh_token),
                        "token_expires_at": timezone.now() + timedelta(seconds=expires_in),
                        "granted_scopes": granted_scopes,
                        "status": CalendarConnection.STATUS_CONNECTED,
                    },
                )
                if not created:
                    if connection.provider_account_id != str(identity["sub"]):
                        raise OAuthFlowError("disconnect_existing_account_first")
                    connection.access_token_encrypted = encrypt_token(tokens["access_token"])
                    connection.refresh_token_encrypted = encrypt_token(refresh_token)
                    connection.token_expires_at = timezone.now() + timedelta(seconds=expires_in)
                    connection.granted_scopes = granted_scopes
                    connection.status = CalendarConnection.STATUS_CONNECTED
                    connection.last_error_code = ""
                    connection.save(update_fields=[
                        "access_token_encrypted", "refresh_token_encrypted", "token_expires_at",
                        "granted_scopes", "status", "last_error_code", "updated_at",
                    ])
        # Calendar names/IDs are fetched only after a successful OAuth exchange and are
        # subsequently filtered to the explicitly selected calendars.
        from .services import refresh_calendar_list

        refresh_calendar_list(
            connection_id=connection.pk,
            workspace_id=state.workspace_id,
            user_id=state.user_id,
        )
        return _redirect("connected")
    except OAuthFlowError as exc:
        return _redirect(exc.code)
    except (ImproperlyConfigured, CalendarProviderError):
        return _redirect("provider_unavailable")
    except Exception as exc:
        logger.warning("calendar_oauth_failed", extra={"exception_type": type(exc).__name__})
        if settings.DEBUG:
            raise
        # Do not put provider responses, authorization codes, or tokens in logs or URLs.
        return _redirect("connection_failed")


def _redirect(status: str) -> HttpResponseRedirect:
    allowed = {
        "connected", "cancelled", "state_invalid", "provider_unavailable", "authorization_failed",
        "provider_response_invalid", "identity_invalid", "insufficient_scope", "refresh_token_missing",
        "disconnect_existing_account_first", "feature_disabled", "connection_failed",
    }
    value = status if status in allowed else "connection_failed"
    response = HttpResponseRedirect(f"{settings.PUBLIC_BASE_URL.rstrip('/')}{FRONTEND_REDIRECT}{value}")
    response.delete_cookie(STATE_COOKIE, path="/api/calendar/google/callback/")
    return response


@require_GET
def google_oauth_callback(request: HttpRequest) -> HttpResponse:
    """Public OAuth redirect endpoint guarded by signed one-use state + same-browser cookie."""
    return complete_google_oauth(request)
