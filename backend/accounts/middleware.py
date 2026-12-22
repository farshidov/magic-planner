"""Postgres RLS tenant context + API usage counters."""

import re

from django.conf import settings
from django.db import connection
from django.db.models import F, Sum
from django.http import JsonResponse
from django.utils import timezone
from rest_framework_simplejwt.authentication import JWTAuthentication
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .models import Profile


AI_SPENDING_PATHS = {"/api/coach/", "/api/hierarchy/propose-attach/", "/api/coach/realtime/", "/api/coach/realtime/delegate/", "/api/coach/realtime/delegate/confirm/", "/api/audio/transcribe/", "/api/audio/live/"}
AI_GOAL_BREAKDOWN_PATH = re.compile(r"/api/goal-breakdown/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/")
AI_ASSISTANT_CHAT_PATH = re.compile(r"/api/interviews/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/chat/")
AI_NON_SPENDING_PATHS = {"/api/coach/realtime/end/", "/api/audio/live/end/", "/api/audio/live/status/"}


def _ai_path(path, method="POST"):
    return method == "POST" and (path in AI_SPENDING_PATHS or bool(AI_GOAL_BREAKDOWN_PATH.fullmatch(path)) or bool(AI_ASSISTANT_CHAT_PATH.fullmatch(path)))


def _queued_ai_path(user, path):
    if path != "/api/hierarchy/propose-attach/" or not getattr(settings, "ASYNC_PROPOSALS_ENABLED", False):
        return False
    from analytics.flags import is_feature_enabled
    from graph.models import Workspace

    workspace = Workspace.objects.filter(owner=user).first()
    return bool(workspace and is_feature_enabled(workspace, "durable_proposals"))


def _is_postgres() -> bool:
    return connection.vendor == "postgresql"


def resolve_request_user(request):
    user = getattr(request, "user", None)
    if user is not None and getattr(user, "is_authenticated", False):
        return user
    try:
        jwt_auth = JWTAuthentication()
        header = jwt_auth.get_header(request)
        if not header:
            return user
        raw = jwt_auth.get_raw_token(header)
        if raw is None:
            return user
        validated = jwt_auth.get_validated_token(raw)
        return jwt_auth.get_user(validated)
    except Exception:
        return user


class TenantRlsMiddleware:
    """Set tenant and per-user timezone context for the request."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = resolve_request_user(request)
        request._workgraph_user = user
        previous_timezone = timezone.get_current_timezone()
        try:
            if user is not None and getattr(user, "is_authenticated", False):
                try:
                    timezone.activate(ZoneInfo(user.profile.timezone))
                except (Profile.DoesNotExist, ValueError, ZoneInfoNotFoundError):
                    timezone.activate(ZoneInfo(settings.TIME_ZONE))
            if _is_postgres():
                uid = ""
                staff = "0"
                if user is not None and getattr(user, "is_authenticated", False):
                    uid = str(user.pk)
                    if user.is_staff or user.is_superuser:
                        staff = "1"
                with connection.cursor() as cur:
                    cur.execute("SELECT set_config('app.user_id', %s, false)", [uid])
                    cur.execute("SELECT set_config('app.is_staff', %s, false)", [staff])
            return self.get_response(request)
        finally:
            try:
                if _is_postgres():
                    with connection.cursor() as cur:
                        cur.execute("SELECT set_config('app.user_id', '', false)")
                        cur.execute("SELECT set_config('app.is_staff', '0', false)")
            finally:
                timezone.activate(previous_timezone)


class UsageMeterMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = resolve_request_user(request)
        path = request.path or ""
        metered = (
            user is not None
            and getattr(user, "is_authenticated", False)
            and path.startswith("/api/")
            and not path.startswith("/api/health")
            and not path.startswith("/api/auth/")
        )
        if metered:
            reason = _limit_reason(user, path, request.method)
            if not reason and _ai_path(path, request.method) and not _queued_ai_path(user, path):
                from jobs.services import reserve_ai_attempt

                reserved, reservation_error = reserve_ai_attempt(user.pk)
                if reserved:
                    request._ai_usage_reserved = True
                else:
                    reason = "ai_daily" if reservation_error == "ai_daily" else "ai"
            if reason:
                detail = (
                    "سهمیه امروز برای گفتگو تمام شد."
                    if reason == "ai_daily"
                    else "سهمیه این ماه تمام شده."
                )
                return JsonResponse(
                    {"detail": detail, "code": "plan_limit", "kind": reason},
                    status=429,
                )
        response = self.get_response(request)
        if (
            user is not None
            and getattr(user, "is_authenticated", False)
            and path.startswith("/api/")
            and not path.startswith("/api/health")
            and not path.startswith("/api/auth/")
        ):
            async_attempts_reserved_by_worker = bool(
                getattr(request, "_async_ai_usage_reserved", False)
            )
            ai = 1 if _ai_path(path, request.method) and not async_attempts_reserved_by_worker and not getattr(request, "_ai_usage_reserved", False) else 0
            _bump(user.pk, ai=ai)
        return response


def _limit_reason(user, path: str, method="POST") -> str | None:
    if path in AI_NON_SPENDING_PATHS:
        return None
    from billing.models import UsageDay
    from .services import ensure_subscription

    today = timezone.localdate()
    ai_path = _ai_path(path, method)
    cap = int(getattr(settings, "GLOBAL_AI_DAILY_CAP", 0) or 0)
    if ai_path and cap > 0:
        today_ai = (
            UsageDay.objects.filter(user=user, day=today).values_list("ai_count", flat=True).first()
            or 0
        )
        if today_ai >= cap:
            return "ai_daily"

    if not getattr(settings, "ENFORCE_PLAN_LIMITS", False):
        return None

    ensure_subscription(user)
    from billing.entitlements import effective_plan

    plan = effective_plan(user)
    month_start = today.replace(day=1)
    usage = UsageDay.objects.filter(user=user, day__gte=month_start).aggregate(
        req=Sum("request_count"), ai=Sum("ai_count")
    )
    req = usage["req"] or 0
    ai = usage["ai"] or 0
    if plan.monthly_request_limit and req >= plan.monthly_request_limit:
        return "requests"
    if ai_path and plan.monthly_ai_limit and ai >= plan.monthly_ai_limit:
        return "ai"
    return None


def _bump(user_id: int, *, ai: int = 0) -> None:
    from billing.models import UsageDay

    today = timezone.localdate()
    row, created = UsageDay.objects.get_or_create(
        user_id=user_id, day=today, defaults={"request_count": 1, "ai_count": ai}
    )
    if not created:
        UsageDay.objects.filter(pk=row.pk).update(
            request_count=F("request_count") + 1,
            ai_count=F("ai_count") + ai,
        )
