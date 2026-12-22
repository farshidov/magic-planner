import math
import time
import uuid
from decimal import Decimal

import requests
from django.conf import settings
from django.db import transaction
from django.utils import timezone
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from accounts.permissions import CanUsePlanner
from ai.quota import ai_unavailable_payload, clear_quota_exhausted, is_quota_error, report_quota_exhausted
from billing.ai_usage import _aggregate, record_usage_event
from billing.ai_pricing import calculate_cost_microusd
from billing.models import AiUsageEvent
from graph.tenant import resolve_request_workspace
from .transcription import MAX_AUDIO_BYTES, MIME_EXTENSIONS, audio_duration, mint_live_transcription, transcribe_audio


def _out_of_credit(exc, source: str) -> bool:
    response = getattr(exc, "response", None)
    if response is None or not is_quota_error(response.status_code, response.text):
        return False
    report_quota_exhausted(source)
    return True


@api_view(["POST"])
@permission_classes([IsAuthenticated, CanUsePlanner])
def transcribe_view(request):
    upload = request.FILES.get("audio")
    mime = (upload.content_type or "").split(";")[0].lower() if upload else ""
    if not upload or mime not in MIME_EXTENSIONS or not 0 < upload.size <= MAX_AUDIO_BYTES:
        return Response({"detail": "فایل صوتی معتبر و کمتر از ۱۰ مگابایت بفرستید."}, status=400)
    audio = upload.read(MAX_AUDIO_BYTES + 1)
    if len(audio) > MAX_AUDIO_BYTES:
        return Response({"detail": "فایل صوتی بیش از حد بزرگ است."}, status=400)
    try:
        duration, source, audio = audio_duration(audio, mime, request.data.get("duration_seconds"))
    except ValueError as exc:
        return Response({"detail": str(exc)}, status=400)
    workspace = resolve_request_workspace(request.user, ensure_default_pack=True)
    model = getattr(settings, "OPENAI_TRANSCRIBE_MODEL", "") or "gpt-transcribe"
    receipt = dict(user=request.user, workspace=workspace, provider="openai", service="transcription", model=model,
                   requested_model=model, request_id=f"transcription-{uuid.uuid4()}")
    if not getattr(settings, "OPENAI_API_KEY", ""):
        record_usage_event(**receipt, status="failed", error_code="missing_api_key", usage_source=source)
        return Response({"detail": "تبدیل صدا روی سرور تنظیم نشده است."}, status=503)
    started = time.perf_counter()
    try:
        result = transcribe_audio(audio, mime)
    except (requests.RequestException, ValueError) as exc:
        unavailable = _out_of_credit(exc, "transcription")
        record_usage_event(**receipt, status="failed", error_code="insufficient_quota" if unavailable else "provider_error", usage_source=source, call_duration_ms=round((time.perf_counter() - started) * 1000))
        if unavailable:
            return Response(ai_unavailable_payload(), status=503)
        return Response({"detail": "تبدیل صدا انجام نشد؛ دوباره تلاش کنید."}, status=502)
    clear_quota_exhausted()
    usage = result.get("usage") if isinstance(result.get("usage"), dict) else {}
    if isinstance(result.get("model"), str) and 0 < len(result["model"]) <= 128:
        receipt["model"] = result["model"]
    provider_duration = usage.get("seconds", usage.get("duration_seconds"))
    if isinstance(provider_duration, (int, float)) and math.isfinite(provider_duration) and provider_duration >= 0:
        usage = {**usage, "duration_seconds": provider_duration}
        source, receipt_status = "provider", "complete"
    else:
        usage = {**usage, "duration_seconds": duration}
        receipt_status = "usage_unconfirmed"
    record_usage_event(**receipt, usage=usage, status=receipt_status, usage_source=source, call_duration_ms=round((time.perf_counter() - started) * 1000))
    return Response({"text": result["text"]})


@api_view(["GET"])
@permission_classes([IsAuthenticated, CanUsePlanner])
def live_transcription_status(request):
    return Response({"enabled": bool(getattr(settings, "LIVE_TRANSCRIPTION_ENABLED", False))})


@api_view(["POST"])
@permission_classes([IsAuthenticated, CanUsePlanner])
def live_transcription_start(request):
    if not getattr(settings, "LIVE_TRANSCRIPTION_ENABLED", False):
        return Response({"detail": "رونویسی زنده در دسترس نیست."}, status=404)
    workspace = resolve_request_workspace(request.user, ensure_default_pack=True)
    model = getattr(settings, "OPENAI_LIVE_TRANSCRIBE_MODEL", "") or "gpt-live-transcribe"
    session_id = f"live-transcription-{uuid.uuid4()}"
    receipt = dict(user=request.user, workspace=workspace, provider="openai", service="transcription", model=model,
                   requested_model=model, request_id=session_id, usage_source="server_timed")
    if not getattr(settings, "OPENAI_API_KEY", ""):
        record_usage_event(**receipt, status="failed", error_code="missing_api_key")
        return Response({"detail": "رونویسی زنده روی سرور تنظیم نشده است."}, status=503)
    started = time.perf_counter()
    try:
        secret = mint_live_transcription()
    except (requests.RequestException, ValueError) as exc:
        unavailable = _out_of_credit(exc, "live_transcription")
        record_usage_event(**receipt, status="failed", error_code="insufficient_quota" if unavailable else "provider_error", call_duration_ms=round((time.perf_counter() - started) * 1000))
        if unavailable:
            return Response(ai_unavailable_payload(), status=503)
        return Response({"detail": "شروع رونویسی زنده انجام نشد."}, status=502)
    clear_quota_exhausted()
    record_usage_event(**receipt, status="usage_unconfirmed", metadata={"live_transcription": True}, call_duration_ms=round((time.perf_counter() - started) * 1000))
    response = Response({"session_id": session_id, "token": secret["value"], "expires_at": secret["expires_at"], "model": model})
    response["Cache-Control"] = "no-store"
    return response


@api_view(["POST"])
@permission_classes([IsAuthenticated, CanUsePlanner])
def live_transcription_end(request):
    session_id = request.data.get("session_id")
    if not isinstance(session_id, str) or not session_id.startswith("live-transcription-"):
        return Response({"detail": "نشست پیدا نشد."}, status=404)
    workspace = resolve_request_workspace(request.user, ensure_default_pack=False)
    with transaction.atomic():
        event = AiUsageEvent.objects.select_for_update().filter(user=request.user, workspace=workspace, provider="openai", service="transcription", request_id=session_id, metadata__live_transcription=True).first()
        if not event:
            return Response({"detail": "نشست پیدا نشد."}, status=404)
        if not event.metadata.get("server_ended"):
            seconds = round(max(0, min(7200, (timezone.now() - event.created_at).total_seconds())), 3)
            was_unknown = event.duration_seconds is None
            was_unpriced = event.cost_microusd is None
            previous = event.duration_seconds or Decimal("0")
            old_cost = event.cost_microusd or 0
            event.duration_seconds = seconds
            event.cost_microusd = calculate_cost_microusd(event.model, {"duration_seconds": seconds})
            event.metadata = {**event.metadata, "server_ended": True}
            event.save(update_fields=["duration_seconds", "cost_microusd", "metadata"])
            _aggregate(event, values={"duration_seconds": Decimal(str(seconds)) - previous, "cost_microusd": (event.cost_microusd or 0) - old_cost,
                                      "unknown_usage_count": -int(was_unknown), "unpriced_count": int(event.cost_microusd is None) - int(was_unpriced)})
    return Response({"ok": True, "status": event.status, "usage_source": event.usage_source})
