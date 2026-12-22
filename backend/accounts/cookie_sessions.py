from __future__ import annotations

from django.conf import settings
from django.core.cache import cache
from django.db import transaction
from django.utils.crypto import salted_hmac
from django.middleware.csrf import CsrfViewMiddleware, get_token
from django.utils import timezone
from rest_framework import status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.token_blacklist.models import OutstandingToken
from rest_framework_simplejwt.tokens import RefreshToken

from .models import AuthSession
from .permissions import AuthBurstThrottle, AuthDailyThrottle
from .services import client_ip, revoke_all_sessions, revoke_session


def _set_csrf_token(request):
    get_token(request._request)


def _csrf_rejected(request) -> bool:
    raw = request._request
    # DRF exempts APIView dispatch from Django's automatic CSRF check, so run the
    # standard middleware check explicitly on the cookie-only session endpoints.
    raw.csrf_processing_done = False
    middleware = CsrfViewMiddleware(lambda _request: None)
    response = middleware.process_view(raw, lambda _request: None, (), {})
    return response is not None


def set_refresh_cookie(response, raw_refresh: str) -> None:
    token = RefreshToken(raw_refresh)
    max_age = max(0, int(token["exp"] - timezone.now().timestamp()))
    response.set_cookie(
        settings.AUTH_REFRESH_COOKIE_NAME,
        raw_refresh,
        max_age=max_age,
        httponly=True,
        secure=settings.AUTH_REFRESH_COOKIE_SECURE,
        samesite=settings.AUTH_REFRESH_COOKIE_SAMESITE,
        path=settings.AUTH_REFRESH_COOKIE_PATH,
    )


def clear_refresh_cookie(response) -> None:
    response.delete_cookie(
        settings.AUTH_REFRESH_COOKIE_NAME,
        path=settings.AUTH_REFRESH_COOKIE_PATH,
        samesite=settings.AUTH_REFRESH_COOKIE_SAMESITE,
    )


def auth_token_response(request, payload: dict, *, status_code=status.HTTP_200_OK) -> Response:
    """Use on login/verify/reset endpoints to keep old bundles compatible while disabled."""
    if not settings.AUTH_COOKIE_MODE:
        return Response(payload, status=status_code)
    raw_refresh = payload.pop("refresh", "")
    payload["cookie_mode"] = True
    response = Response(payload, status=status_code)
    if raw_refresh:
        set_refresh_cookie(response, raw_refresh)
    _set_csrf_token(request)
    response["Cache-Control"] = "no-store"
    return response


def _recover_rotation(key):
    """Retry the same interrupted exchange only while its successor is current."""
    jti = cache.get(key)
    if not jti:
        return None, None
    with transaction.atomic():
        session = AuthSession.objects.select_for_update().filter(jti=jti, revoked_at__isnull=True).first()
        if not session or not session.active or not session.user.is_active:
            return None, None
        raw = OutstandingToken.objects.filter(jti=jti, user_id=session.user_id).values_list("token", flat=True).first()
        if not raw:
            return None, None
        try:
            current = RefreshToken(raw)
        except TokenError:
            return None, None
        return {"access": str(current.access_token), "session_id": session.pk}, raw


def rotate_refresh(raw_refresh: str, request, *, retry_id=None):
    # The client persists a random nonce before sending a bearer refresh. A lost
    # response can then be recovered without accepting the old token on its own.
    # Cache only the successor's identifier, never either token or the nonce.
    key = None
    if retry_id and retry_id.version == 4:
        digest = salted_hmac("planner.rotation", f"{retry_id}:{raw_refresh}", algorithm="sha256").hexdigest()
        key = f"auth:rotation:{digest}"
    try:
        old = RefreshToken(raw_refresh)
    except (TokenError, TypeError, ValueError):
        return _recover_rotation(key) if key else (None, None)
    jti = str(old.get("jti") or "")
    try:
        user_id = int(old.get("user_id"))
    except (TypeError, ValueError, OverflowError):
        return None, None
    if not jti:
        return None, None

    with transaction.atomic():
        session = AuthSession.objects.select_for_update().filter(
            jti=jti, revoked_at__isnull=True
        ).first()
        if not session and key:
            return _recover_rotation(key)
        if not session or not session.active or session.user_id != user_id:
            return None, None
        user = session.user
        if not user.is_active:
            return None, None
        old.blacklist()
        new = RefreshToken.for_user(user)
        session.jti = str(new["jti"])
        session.last_seen_at = timezone.now()
        session.expires_at = timezone.now() + new.lifetime
        session.ip = client_ip(request) or session.ip
        session.save(update_fields=["jti", "last_seen_at", "expires_at", "ip"])
        access = str(new.access_token)
        refresh = str(new)
        if key:
            cache.set(key, session.jti, timeout=600)
    return {"access": access, "session_id": session.id}, refresh


def _csrf_error():
    return Response(
        {"detail": "درخواست نشست معتبر نیست؛ صفحه را تازه کنید.", "code": "csrf_failed"},
        status=status.HTTP_403_FORBIDDEN,
    )


def _unavailable():
    return Response({"detail": "انتقال نشست امن هنوز فعال نیست."}, status=status.HTTP_404_NOT_FOUND)


class SessionModeView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    def get(self, request):
        response = Response({"cookie_mode": bool(settings.AUTH_COOKIE_MODE)})
        response["Cache-Control"] = "no-store"
        if settings.AUTH_COOKIE_MODE:
            _set_csrf_token(request)
        return response


class LegacySessionMigrationView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [AuthBurstThrottle, AuthDailyThrottle]

    def post(self, request):
        if not settings.AUTH_COOKIE_MODE:
            return _unavailable()
        if _csrf_rejected(request):
            return _csrf_error()
        raw_refresh = request.data.get("refresh")
        if not isinstance(raw_refresh, str) or not raw_refresh:
            return Response({"detail": "نشست پیشین معتبر نیست."}, status=status.HTTP_400_BAD_REQUEST)
        payload, new_refresh = rotate_refresh(raw_refresh, request._request)
        if payload is None:
            # A prior migration response may have been lost after its new cookie
            # was committed. Keep that cookie available for the refresh fallback.
            return Response({"detail": "نشست پیشین دیگر فعال نیست.", "code": "session_migration_expired"}, status=401)
        payload["cookie_mode"] = True
        response = Response(payload)
        set_refresh_cookie(response, new_refresh)
        _set_csrf_token(request)
        response["Cache-Control"] = "no-store"
        return response


class CookieRefreshView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [AuthBurstThrottle, AuthDailyThrottle]

    def post(self, request):
        if not settings.AUTH_COOKIE_MODE:
            return _unavailable()
        if _csrf_rejected(request):
            return _csrf_error()
        raw_refresh = request.COOKIES.get(settings.AUTH_REFRESH_COOKIE_NAME, "")
        payload, new_refresh = rotate_refresh(raw_refresh, request._request)
        if payload is None:
            # Another tab may have rotated this exact cookie concurrently. Do not
            # let the losing response clear the winner's Set-Cookie value.
            response = Response({"detail": "نشست منقضی است. دوباره وارد شوید.", "code": "session_expired"}, status=401)
            response["Cache-Control"] = "no-store"
            return response
        payload["cookie_mode"] = True
        response = Response(payload)
        set_refresh_cookie(response, new_refresh)
        _set_csrf_token(request)
        response["Cache-Control"] = "no-store"
        return response


class CookieLogoutView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        if not settings.AUTH_COOKIE_MODE:
            return _unavailable()
        if _csrf_rejected(request):
            return _csrf_error()
        if request.data.get("all") is True:
            revoke_all_sessions(request.user)
        else:
            raw_refresh = request.COOKIES.get(settings.AUTH_REFRESH_COOKIE_NAME, "")
            try:
                token = RefreshToken(raw_refresh)
                session = AuthSession.objects.filter(
                    user=request.user,
                    jti=str(token.get("jti") or ""),
                    revoked_at__isnull=True,
                ).first()
                if session:
                    revoke_session(session)
            except (TokenError, TypeError, ValueError):
                pass
        response = Response({"ok": True})
        clear_refresh_cookie(response)
        response["Cache-Control"] = "no-store"
        return response
