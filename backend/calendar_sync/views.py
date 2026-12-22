from __future__ import annotations

from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.http import HttpResponse
from django.utils import timezone
from rest_framework import status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response

from analytics.flags import is_feature_enabled
from graph.models import Workspace
from graph.tenant import resolve_request_workspace

from .models import (
    CalendarConnection, CalendarOAuthState, CalendarReconciliationCase,
    CalendarSyncCursor, ExternalCalendar, PlannerCalendar,
)
from .oauth import MIRROR_SCOPE, STATE_COOKIE, oauth_is_configured, start_google_oauth, google_oauth_callback
from .serializers import AvailabilityQuerySerializer, SelectCalendarsSerializer
from .services import (
    calendar_sync_enabled,
    merged_busy_periods,
    queue_calendar_sync,
    refresh_calendar_list,
)


def _workspace(user):
    return resolve_request_workspace(user, create=False)


def _safe_connection(connection):
    if connection is None:
        return None
    def cursor_sync_at(row):
        try:
            return row.sync_cursor.last_synced_at
        except CalendarSyncCursor.DoesNotExist:
            return None

    try:
        planner_calendar = connection.planner_calendar
    except PlannerCalendar.DoesNotExist:
        planner_calendar = None
    open_cases = []
    if planner_calendar:
        open_cases = [
            {
                "id": str(row.pk),
                "kind": row.kind,
                "focus_block_id": str(row.focus_block_id or row.link.focus_block_id) if row.focus_block_id or row.link_id else None,
                "task_title": (
                    row.focus_block.task.title if row.focus_block_id
                    else row.link.focus_block.task.title if row.link_id else None
                ),
                "local_start_at": row.local_start_at,
                "local_end_at": row.local_end_at,
                "external_start_at": row.external_start_at,
                "external_end_at": row.external_end_at,
                "status": row.status,
            }
            for row in CalendarReconciliationCase.objects.filter(
                workspace_id=connection.workspace_id,
                status=CalendarReconciliationCase.STATUS_OPEN,
            ).select_related("link__focus_block__task", "focus_block__task").order_by("created_at")[:20]
        ]
    return {
        "provider": "google",
        "status": connection.status,
        "mirror_scope_granted": MIRROR_SCOPE in set(connection.granted_scopes or []),
        "last_successful_sync_at": connection.last_successful_sync_at,
        "last_error_code": connection.last_error_code,
        "calendars": [
            {
                "id": str(row.pk),
                "summary": row.summary or "تقویم بدون عنوان",
                "time_zone": row.time_zone,
                "selected": row.selected,
                "active": row.active,
                "sync_status": row.sync_status,
                "last_successful_sync_at": cursor_sync_at(row),
                "last_error_code": row.last_error_code,
            }
            for row in connection.calendars.order_by("summary", "provider_calendar_id")
        ],
        "planner_calendar": ({
            "status": planner_calendar.status,
            "mirror_enabled": planner_calendar.mirror_enabled,
            "last_error_code": planner_calendar.last_error_code,
            "last_reconciled_at": planner_calendar.last_reconciled_at,
            "open_cases": open_cases,
        } if planner_calendar else None),
    }


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def connection_view(request):
    workspace = _workspace(request.user)
    if workspace is None:
        return Response({"code": "workspace_missing", "message": "فضای کاری پیدا نشد."}, status=404)
    connection = CalendarConnection.objects.filter(workspace=workspace).first()
    enabled = calendar_sync_enabled(workspace)
    return Response({
        "enabled": enabled,
        "mirroring_enabled": is_feature_enabled(workspace, "calendar_mirroring"),
        "configured": oauth_is_configured(),
        "connection": _safe_connection(connection),
    })


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def connect_google_view(request):
    workspace = _workspace(request.user)
    if workspace is None:
        return Response({"code": "workspace_missing", "message": "فضای کاری پیدا نشد."}, status=404)
    if not calendar_sync_enabled(workspace):
        return Response({"code": "feature_unavailable", "message": "اتصال تقویم هنوز برای این فضا فعال نیست."}, status=404)
    if not oauth_is_configured():
        return Response({"code": "calendar_not_configured", "message": "اتصال تقویم هنوز آماده نیست."}, status=503)
    try:
        include_mirroring = request.data.get("include_mirroring") is True
        if include_mirroring and not is_feature_enabled(workspace, "calendar_mirroring"):
            return Response({"code": "feature_unavailable", "message": "همگام‌سازی نوشتنی در این فضا فعال نیست."}, status=404)
        authorization_url, browser_cookie = start_google_oauth(
            request, workspace, include_mirroring=include_mirroring
        )
    except Exception:
        return Response({"code": "calendar_setup_error", "message": "شروع اتصال تقویم ممکن نشد."}, status=503)
    response = Response({"authorization_url": authorization_url})
    response.set_cookie(
        STATE_COOKIE,
        browser_cookie,
        max_age=settings.CALENDAR_OAUTH_STATE_TTL_SECONDS,
        httponly=True,
        secure=settings.CALENDAR_COOKIE_SECURE,
        samesite="Lax",
        path="/api/calendar/google/callback/",
    )
    return response


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def enable_calendar_mirroring_view(request):
    workspace = _workspace(request.user)
    if workspace is None or not calendar_sync_enabled(workspace) or not is_feature_enabled(workspace, "calendar_mirroring"):
        return Response({"code": "feature_unavailable", "message": "همگام‌سازی تقویم در این فضا فعال نیست."}, status=404)
    from .mirror import request_planner_calendar
    from .google import CalendarProviderError

    try:
        calendar = request_planner_calendar(workspace, request.user)
    except CalendarProviderError as exc:
        status_code = 409 if exc.code in {"calendar_not_connected", "mirror_consent_required"} else 503
        messages = {
            "calendar_not_connected": "ابتدا تقویم گوگل را وصل کنید.",
            "mirror_consent_required": "برای نوشتن فقط در تقویم اختصاصی برنامه‌ریز، دسترسی جداگانه را تأیید کنید.",
            "feature_unavailable": "همگام‌سازی تقویم در این فضا فعال نیست.",
        }
        return Response({"code": exc.code, "message": messages.get(exc.code, "شروع همگام‌سازی ممکن نشد.")}, status=status_code)
    return Response({
        "status": calendar.status,
        "message": "تقویم اختصاصی برنامه‌ریز در صف آماده‌سازی است.",
    }, status=202)


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def resolve_calendar_reconciliation_case_view(request, pk):
    workspace = _workspace(request.user)
    if workspace is None or not calendar_sync_enabled(workspace) or not is_feature_enabled(workspace, "calendar_mirroring"):
        return Response({"code": "feature_unavailable", "message": "همگام‌سازی تقویم در این فضا فعال نیست."}, status=404)
    choice = request.data.get("choice", "")
    if choice not in {"keep_local", "accept_external", "link", "ignore"}:
        return Response({"code": "resolution_invalid", "message": "انتخاب معتبر نیست."}, status=400)
    from .mirror import resolve_reconciliation_case
    from .google import CalendarProviderError

    try:
        case = resolve_reconciliation_case(workspace, request.user, str(pk), choice)
    except CalendarProviderError as exc:
        status_code = 404 if exc.code == "reconciliation_case_unavailable" else 409 if exc.status == 409 or exc.code in {"reconciliation_case_stale", "focus_block_overlap"} else 400
        messages = {
            "reconciliation_case_unavailable": "تغییر موردنظر دیگر در دسترس نیست.",
            "reconciliation_case_stale": "تقویم دوباره تغییر کرده است؛ فهرست را تازه کنید.",
            "focus_block_overlap": "این زمان با برنامهٔ دیگری هم‌پوشانی دارد.",
            "reconciliation_event_invalid": "زمان تازه‌شده را نمی‌توان به‌عنوان برنامه پذیرفت.",
            "resolution_invalid": "این انتخاب برای تغییر موردنظر پشتیبانی نمی‌شود.",
        }
        return Response({"code": exc.code, "message": messages.get(exc.code, "تغییر تقویم اعمال نشد.")}, status=status_code)
    return Response({"resolved": True, "case_id": str(case.pk), "resolution": case.resolution})


@api_view(["POST"])
@permission_classes([AllowAny])
def google_calendar_mirror_webhook_view(request):
    from .mirror import accept_calendar_notification

    if not accept_calendar_notification(request.headers):
        return Response(status=404)
    # Google sends headers only. The body is intentionally ignored; workers fetch state.
    return Response(status=204)


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def select_calendars_view(request):
    workspace = _workspace(request.user)
    if workspace is None or not calendar_sync_enabled(workspace):
        return Response({"code": "feature_unavailable", "message": "تقویم در دسترس نیست."}, status=404)
    connection = CalendarConnection.objects.filter(
        workspace=workspace, status=CalendarConnection.STATUS_CONNECTED
    ).first()
    if connection is None:
        return Response({"code": "calendar_not_connected", "message": "ابتدا تقویم را وصل کنید."}, status=409)
    serializer = SelectCalendarsSerializer(data=request.data)
    if not serializer.is_valid():
        return Response({"code": "validation_error", "message": "انتخاب تقویم معتبر نیست.", "errors": serializer.errors}, status=400)
    calendar_ids = serializer.validated_data["calendar_ids"]
    rows = list(ExternalCalendar.objects.filter(
        workspace=workspace,
        connection=connection,
        active=True,
        pk__in=calendar_ids,
    ).select_related("workspace"))
    if len(rows) != len(calendar_ids):
        return Response({"code": "calendar_selection_invalid", "message": "یکی از تقویم‌ها دیگر در دسترس نیست."}, status=409)
    now = timezone.now()
    with transaction.atomic():
        Workspace.objects.select_for_update().get(pk=workspace.pk)
        ExternalCalendar.objects.filter(
            workspace=workspace, connection=connection, active=True
        ).exclude(pk__in=calendar_ids).update(selected=False, updated_at=now)
        ExternalCalendar.objects.filter(pk__in=calendar_ids).update(selected=True, updated_at=now)
        for row in rows:
            row.selected = True
            queue_calendar_sync(row, user_id=request.user.pk)
    return Response({"selected": len(rows), "message": "تقویم‌های انتخاب‌شده ذخیره شدند."})


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def refresh_calendars_view(request):
    workspace = _workspace(request.user)
    if workspace is None or not calendar_sync_enabled(workspace):
        return Response({"code": "feature_unavailable", "message": "تقویم در دسترس نیست."}, status=404)
    connection = CalendarConnection.objects.filter(
        workspace=workspace, status=CalendarConnection.STATUS_CONNECTED
    ).first()
    if connection is None:
        return Response({"code": "calendar_not_connected", "message": "ابتدا تقویم را وصل کنید."}, status=409)
    try:
        count = refresh_calendar_list(
            connection_id=connection.pk, workspace_id=workspace.pk, user_id=request.user.pk
        )
    except Exception:
        return Response({"code": "calendar_provider_unavailable", "message": "تقویم‌ها دریافت نشدند؛ دوباره تلاش کنید."}, status=503)
    return Response({"calendar_count": count, "message": "فهرست تقویم‌ها به‌روز شد."})


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def availability_view(request):
    workspace = _workspace(request.user)
    if workspace is None or not calendar_sync_enabled(workspace):
        return Response({"code": "feature_unavailable", "message": "تقویم در دسترس نیست."}, status=404)
    serializer = AvailabilityQuerySerializer(data=request.query_params)
    if not serializer.is_valid():
        return Response({"code": "validation_error", "message": "بازهٔ زمانی معتبر نیست.", "errors": serializer.errors}, status=400)
    start_at, end_at = serializer.validated_data["start"], serializer.validated_data["end"]
    now = timezone.now()
    lower = now - timedelta(days=settings.CALENDAR_SYNC_PAST_DAYS + 2)
    upper = now + timedelta(days=settings.CALENDAR_SYNC_FUTURE_DAYS + 2)
    if start_at < lower or end_at > upper:
        return Response({"code": "availability_out_of_range", "message": "این بازه بیرون از محدودهٔ تقویم همگام‌شده است."}, status=400)
    selected = ExternalCalendar.objects.filter(
        workspace=workspace, active=True, selected=True,
        connection__status=CalendarConnection.STATUS_CONNECTED,
    ).select_related("sync_cursor")
    selected_count = selected.count()
    cutoff = now - timedelta(seconds=settings.CALENDAR_SYNC_MAX_STALENESS_SECONDS)
    stale_count = sum(
        1 for calendar in selected
        if calendar.sync_status != ExternalCalendar.SYNC_READY
        or not getattr(calendar, "sync_cursor", None)
        or calendar.sync_cursor.last_synced_at is None
        or calendar.sync_cursor.last_synced_at < cutoff
    )
    latest_sync = CalendarConnection.objects.filter(workspace=workspace).values_list(
        "last_successful_sync_at", flat=True
    ).first()
    ready = selected_count > 0 and stale_count == 0
    return Response({
        "busy_periods": merged_busy_periods(workspace=workspace, start_at=start_at, end_at=end_at) if ready else [],
        "selected_calendar_count": selected_count,
        "availability_ready": ready,
        "stale_calendar_count": stale_count,
        "last_successful_sync_at": latest_sync,
    })


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def sync_selected_view(request):
    workspace = _workspace(request.user)
    if workspace is None or not calendar_sync_enabled(workspace):
        return Response({"code": "feature_unavailable", "message": "تقویم در دسترس نیست."}, status=404)
    calendars = list(ExternalCalendar.objects.filter(
        workspace=workspace, active=True, selected=True,
        connection__status=CalendarConnection.STATUS_CONNECTED,
    ).select_related("workspace"))
    if not calendars:
        return Response({"code": "calendar_not_selected", "message": "ابتدا دست‌کم یک تقویم را انتخاب کنید."}, status=409)
    with transaction.atomic():
        Workspace.objects.select_for_update().get(pk=workspace.pk)
        for calendar in calendars:
            queue_calendar_sync(calendar, user_id=request.user.pk)
    return Response({"queued": len(calendars), "message": "همگام‌سازی در صف قرار گرفت."}, status=202)


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def disconnect_google_view(request):
    workspace = _workspace(request.user)
    if workspace is None:
        return Response({"code": "workspace_missing", "message": "فضای کاری پیدا نشد."}, status=404)
    connection = CalendarConnection.objects.filter(workspace=workspace).first()
    if connection is None:
        return Response({"disconnected": True})
    from .crypto import decrypt_token
    from .google import GoogleCalendarClient

    try:
        refresh = decrypt_token(connection.refresh_token_encrypted)
        access = decrypt_token(connection.access_token_encrypted)
    except Exception:
        refresh = access = ""
    # Revoke outside any database transaction. The local token store is removed even
    # when Google is unavailable, so background work can no longer use the connection.
    client = GoogleCalendarClient(connection)
    try:
        if refresh:
            client.revoke(refresh)
        elif access:
            client.revoke(access)
    except Exception:
        # Local disconnection remains authoritative if Google's revocation endpoint is down.
        pass
    with transaction.atomic():
        Workspace.objects.select_for_update().get(pk=workspace.pk)
        CalendarConnection.objects.filter(pk=connection.pk, workspace=workspace).delete()
        CalendarOAuthState.objects.filter(workspace=workspace).delete()
    return Response({"disconnected": True, "message": "اتصال تقویم قطع و داده‌های همگام‌شده پاک شد."})


@api_view(["GET"])
@permission_classes([AllowAny])
def google_callback_view(request):
    return google_oauth_callback(request._request)
