from datetime import date, datetime, timedelta
import hashlib
import json
import time
import uuid
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.conf import settings
from django.db.models import Count, Q
from django.db import transaction
from django.db.models.deletion import ProtectedError
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework import status, viewsets
from rest_framework.decorators import action, api_view, permission_classes
from accounts.permissions import CanUsePlanner
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from analytics.events import record_product_event
from analytics.flags import is_feature_enabled
from ai.proposals import decision_summary, link_draft_decisions
from ai.quota import ai_unavailable_payload, hit_since
from semantic_judgments.learning import record_draft_outcome
from billing.ai_usage import finish_realtime_usage, record_usage_event, start_realtime_usage
from billing.models import AiUsageEvent
from .attach import AttachError, apply_batch, propose_attach, sanitize_ops
from .catalog import MEMORY_CONTENT_MAX, public_catalog
from .coach import (
    archive_memory,
    create_stated_memory,
    execute_coach_tool,
    handle_say,
    pending_draft,
    session_payload,
    set_pref,
)
from .dates import jalali_pretty, month_grid, local_today
from .models import Draft, IdempotencyRecord, Memory, PackInstall, TranscriptSnippet, WorkItem, Workspace
from .idempotency import IDEMPOTENCY_CONFLICT, remember_response, replay_or_lock, request_fingerprint
from .packs import PACK_COPY, install_pack, should_coach, uninstall_pack
from .ranker import rank_today
from .recurrence import RecurrenceConflict, read_undo_token, remove_unused_successor
from .realtime import RealtimeError, RealtimeExchange, exchange_sdp
from .turn import ice_servers_for
from .live_delegation import classify_live_delegation, explicit_action, route_chip, route_choices
from .attach_llm import AttachLLMError
from .reminders import build_reminders
from . import trash
from .serializers import (
    ApplyDraftSerializer,
    CaptureSerializer,
    CoachSerializer,
    CoachToolSerializer,
    CurrentSerializer,
    FocusSerializer,
    MemoryWriteSerializer,
    PackSerializer,
    PinSerializer,
    PrefsSerializer,
    ProposeAttachSerializer,
    RealtimeOfferSerializer,
    RealtimeSessionEndSerializer,
    RealtimeDelegateSerializer,
    RealtimeRouteConfirmSerializer,
    SaySerializer,
    WorkItemSerializer,
)
from .services import classify_capture, coach_high_level, parse_metric_speech
from .goal_suggestions import request_goal_suggestion, public_suggestion
from .goal_breakdown import GoalBreakdownError, create_goal_breakdown_draft, sanitize_children
from .defaults import apply_level_defaults
from .tenant import resolve_request_workspace
from push_notifications.config import vapid_configuration_ready
from push_notifications.models import DailyPushDelivery, ItemPushDelivery, WebPushSubscription


def _workspace(user) -> Workspace:
    return resolve_request_workspace(user, ensure_default_pack=True)


def _annotated_items(ws):
    return ws.items.select_related("parent__parent__parent", "task_schedule").annotate(
        children_count_ann=Count("children", filter=Q(children__deleted_at__isnull=True))
    )


def _item_context(ws):
    return {"workspace": ws, "today": local_today()}


def _draft_analytics_source(kind):
    return {
        Draft.KIND_CAPTURE: "capture",
        Draft.KIND_COACH: "coach",
        Draft.KIND_PRIORITIZE: "manual",
        Draft.KIND_MEMORY: "coach",
        Draft.KIND_ATTACH: "hierarchy",
        Draft.KIND_ONBOARDING: "onboarding",
        Draft.KIND_WEEKLY_ADJUSTMENT: "weekly_review",
        Draft.KIND_EXPERIMENT: "strategy_experiment",
        Draft.KIND_GOAL_BREAKDOWN: "goal_breakdown",
    }.get(kind, "system")


def _record_draft_accepted(ws, draft, accepted, request=None):
    keys = set(draft.payload or {}) | set(accepted or {})
    edit_count = min(sum((draft.payload or {}).get(key) != (accepted or {}).get(key) for key in keys), 100)
    record_draft_outcome(draft, action="edit" if edit_count else "accept", accepted=accepted)
    record_product_event(
        ws,
        "proposal_accepted",
        event_key=f"proposal_accepted:{draft.pk}",
        entity_type="draft",
        entity_id=draft.pk,
        properties={"source": _draft_analytics_source(draft.kind), "accepted": True, "edit_count": edit_count},
        request=request,
    )


def _record_draft_registry(ws, draft, request=None):
    link_draft_decisions(draft)


def _user_repaired_draft(draft, accepted):
    fields = {
        Draft.KIND_ATTACH: {"ops"}, Draft.KIND_ONBOARDING: {"ops"},
        Draft.KIND_GOAL_BREAKDOWN: {"children"}, Draft.KIND_WEEKLY_ADJUSTMENT: {"adjustments"},
        Draft.KIND_MEMORY: {"content"},
    }.get(draft.kind, {"title", "body", "due_on", "defer_on", "remind_time", "importance", "urgency", "estimated_minutes", "recurrence", "parent_id"})
    if draft.payload.get("action") == "set_preference":
        fields = {"value"}
    return any(field in accepted and accepted[field] != draft.payload.get(field) for field in fields)


def _make_draft(ws, kind, payload, request=None) -> Draft:
    ttl = timedelta(minutes=getattr(settings, "DRAFT_TTL_MINUTES", 30))
    draft = Draft.objects.create(
        workspace=ws,
        kind=kind,
        payload=payload,
        expires_at=timezone.now() + ttl,
    )
    record_product_event(
        ws,
        "proposal_created",
        event_key=f"proposal_created:{draft.pk}",
        entity_type="draft",
        entity_id=draft.pk,
        properties={"source": _draft_analytics_source(kind)},
        request=request,
    )
    _record_draft_registry(ws, draft, request=request)
    return draft


GRAPH_PERMS = [IsAuthenticated, CanUsePlanner]


def _create_item_from_accepted(ws, accepted) -> WorkItem:
    raw_status = accepted.get("status") or (WorkItem.STATUS_IN_PROGRESS if (accepted.get("okr_level") or WorkItem.OKR_TASK) == WorkItem.OKR_TASK else WorkItem.STATUS_NOT_STARTED)
    if raw_status == "open":
        raw_status = WorkItem.STATUS_IN_PROGRESS
    data = {
        "title": accepted.get("title") or accepted.get("suggested_title") or "بدون عنوان",
        "body": accepted.get("body") or "",
        "okr_level": accepted.get("okr_level") or WorkItem.OKR_TASK,
        "is_project": bool(accepted.get("is_project")),
        "status": raw_status,
        "due_on": accepted.get("due_on"),
        "start_on": accepted.get("start_on"),
        "end_on": accepted.get("end_on"),
        "remind_time": accepted.get("remind_time"),
        "theme": accepted.get("theme") or "",
        "priority": accepted.get("priority") or "",
        "okr_status": accepted.get("okr_status") or "",
        "urgency": accepted.get("urgency"),
        "importance": accepted.get("importance"),
        "metric_target": accepted.get("metric_target"),
        "metric_current": accepted.get("metric_current"),
        "metric_unit": accepted.get("metric_unit") or "",
        "recurrence": accepted.get("recurrence") or WorkItem.RECUR_NONE,
    }
    for field in ('planned_on', 'schedule_start_time', 'schedule_duration_minutes', 'remind_basis', 'primary_context_id', 'related_context_ids', 'task_pattern_id'):
        if field in accepted:
            data[field] = accepted[field]
    parent_id = accepted.get("parent_id")
    if parent_id:
        data["parent_id"] = parent_id
    ser = WorkItemSerializer(data=data, context=_item_context(ws))
    if not ser.is_valid():
        detail = ser.errors
        if isinstance(detail, dict):
            first = next(iter(detail.values()), "ساخته نشد")
            if isinstance(first, list) and first:
                first = first[0]
            raise ValueError(str(first))
        raise ValueError("ساخته نشد")
    return ser.save()


class WorkItemViewSet(viewsets.ModelViewSet):
    serializer_class = WorkItemSerializer
    permission_classes = GRAPH_PERMS

    def get_workspace(self):
        # Resolve once per request: get_queryset and get_serializer_context both need it.
        if getattr(self, "_workspace_cache", None) is None:
            self._workspace_cache = _workspace(self.request.user)
        return self._workspace_cache

    def get_queryset(self):
        ws = self.get_workspace()
        qs = _annotated_items(ws)
        focus = self.request.query_params.get("descendant_of") or self.request.query_params.get(
            "focus_id"
        )
        if focus:
            root = get_object_or_404(WorkItem, pk=focus, workspace=ws)
            ids = {root.pk} | root.descendant_ids()
            qs = qs.filter(pk__in=ids)
        return qs

    def get_serializer_context(self):
        ctx = super().get_serializer_context()
        ctx["workspace"] = self.get_workspace()
        if getattr(self.request, "_closure_undo", False):
            ctx["closure_undo"] = True
        return ctx

    @transaction.atomic
    def update(self, request, *args, **kwargs):
        if not kwargs.get("partial"):
            Workspace.objects.select_for_update().get(pk=self.get_workspace().pk)
        return super().update(request, *args, **kwargs)

    @transaction.atomic
    def partial_update(self, request, *args, **kwargs):
        ws = self.get_workspace()
        body = dict(request.data) if isinstance(request.data, dict) else {}
        key = str(body.pop("idempotency_key", "") or "")
        if len(key) > 64:
            return Response({"detail": "کلید تکرار معتبر نیست.", "code": "idempotency_key_invalid"}, status=status.HTTP_400_BAD_REQUEST)
        body_for_hash = {field: value for field, value in body.items() if field != "updated_at"}
        ws = Workspace.objects.select_for_update().get(pk=ws.pk)
        if key:
            fingerprint, replay = replay_or_lock(ws, "workitem.patch", key, {
                "item_id": str(kwargs.get("pk") or ""),
                "expected_revision": body.get("updated_at"),
                "changes": body_for_hash,
            })
            if replay:
                return replay
        item = self.get_object()
        item = get_object_or_404(WorkItem.objects.select_for_update().filter(workspace=ws), pk=item.pk)
        expected_revision = body.get('expected_revision')
        if expected_revision is not None and (isinstance(expected_revision, bool) or expected_revision != item.revision):
            return Response({'detail': 'کارت تغییر کرده است؛ دوباره بارگذاری کنید.', 'code': 'revision_conflict'}, status=409)
        sent = body.get("updated_at")
        if sent:
            client_ts = parse_datetime(str(sent))
            if client_ts is None:
                return Response(
                    {"detail": "نسخهٔ کارت معتبر نیست. دوباره بارگذاری کنید.", "code": "revision_invalid"},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            if client_ts is not None and timezone.is_naive(client_ts):
                client_ts = timezone.make_aware(client_ts, timezone.get_current_timezone())
            if item.updated_at != client_ts:
                return Response(
                    {"detail": "این کارت از جای دیگری تغییر کرده. دوباره تازه‌سازی کنید و تعارض را بررسی کنید.", "code": "stale_revision"},
                    status=status.HTTP_409_CONFLICT,
                )
        if body.get("restart_routine"):
            from .lifecycle import restart_routine
            item = restart_routine(WorkItem.objects.select_related("parent__parent__parent").get(pk=item.pk))
            response = Response(WorkItemSerializer(item, context=self.get_serializer_context()).data)
            if key:
                return remember_response(ws, "workitem.patch", key, fingerprint, response)
            return response
        if "closure_undo_token" in body:
            from .lifecycle import undo_closure
            undo_closure(item, body["closure_undo_token"], body.get("status"))
            request._closure_undo = True
        if "recurrence_undo_token" in body:
            try:
                spawned_id = read_undo_token(item, body["recurrence_undo_token"], body.get("status"))
                remove_unused_successor(ws, spawned_id)
            except RecurrenceConflict as exc:
                transaction.set_rollback(True)
                return Response({"detail": str(exc), "code": "recurrence_undo_conflict"}, status=409)
        # DRF serializers ignore unknown fields, so the idempotency metadata can
        # remain in request.data while never becoming a WorkItem column.
        response = super().partial_update(request, *args, **kwargs)
        if key:
            return remember_response(ws, "workitem.patch", key, fingerprint, response)
        return response

    def destroy(self, request, *args, **kwargs):
        """Move to the trash. ?mode=subtree (default) takes everything under it; keep_children orphans them."""
        item = self.get_object()
        mode = request.query_params.get("mode") or trash.MODE_SUBTREE
        if mode not in {trash.MODE_SUBTREE, trash.MODE_KEEP_CHILDREN}:
            return Response({"detail": "حالت حذف نامعتبر است.", "code": "invalid_mode"}, status=status.HTTP_400_BAD_REQUEST)
        return Response(trash.soft_delete(item, mode=mode))

    @action(detail=True, methods=["get"], url_path="delete-preview")
    def delete_preview(self, request, pk=None):
        return Response(trash.preview(self.get_object()))

    @action(detail=True, methods=["post"], url_path="current")
    def current(self, request, pk=None):
        item = self.get_object()
        ser = CurrentSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        if ser.validated_data.get("transcript"):
            parsed = parse_metric_speech(ser.validated_data["transcript"])
            if parsed is None:
                return Response(
                    {"detail": "عدد در گفتار پیدا نشد. کدام معیار؟"},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            value = parsed
        else:
            value = ser.validated_data["metric_current"]
        if value is not None and value < 0:
            return Response({"detail": "فعلی نمی‌تواند منفی باشد."}, status=400)
        item.metric_current = value
        item.metric_current_changed_at = timezone.now()
        item.save(update_fields=["metric_current", "metric_current_changed_at", "updated_at"])
        return Response(WorkItemSerializer(item, context=self.get_serializer_context()).data)


@api_view(["GET"])
@permission_classes(GRAPH_PERMS)
def today_view(request):
    ws = _workspace(request.user)
    qs = list(_annotated_items(ws))
    focus = request.query_params.get("descendant_of")
    if focus:
        root = get_object_or_404(WorkItem, pk=focus, workspace=ws)
        ids = {root.pk} | root.descendant_ids()
        qs = [i for i in qs if i.pk in ids]
    ranked = rank_today(qs)
    ser = WorkItemSerializer(ranked, many=True, context=_item_context(ws))
    copy = PACK_COPY["okr"]
    from .stats import today_summary
    return Response(
        {
            "items": ser.data,
            "summary": today_summary(ws, ranked),
            "empty_copy": copy["empty_today"],
            "cta_tree": copy["cta_tree"],
            "cta_inbox": copy["cta_inbox"],
            "today": local_today().isoformat(),
            "jalali_today": jalali_pretty(local_today()),
        }
    )


@api_view(["GET", "POST", "DELETE"])
@permission_classes(GRAPH_PERMS)
def packs_view(request):
    ws = _workspace(request.user)
    if request.method == "GET":
        return Response(
            {
                "installed": ws.installed_packs,
                "focus_id": str(ws.last_focus_id) if ws.last_focus_id else None,
            }
        )
    if request.method == "DELETE":
        pack = request.data.get("pack") or request.query_params.get("pack")
        if pack != PackInstall.PACK_OKR:
            return Response({"detail": "pack نامعتبر"}, status=400)
        uninstall_pack(ws, pack)
        return Response({"installed": ws.installed_packs})
    ser = PackSerializer(data=request.data)
    ser.is_valid(raise_exception=True)
    for pack in ser.validated_data["packs"]:
        install_pack(ws, pack)
    return Response({"installed": ws.installed_packs})


@api_view(["POST"])
@permission_classes(GRAPH_PERMS)
def focus_view(request):
    ws = _workspace(request.user)
    ser = FocusSerializer(data=request.data)
    ser.is_valid(raise_exception=True)
    fid = ser.validated_data.get("focus_id")
    if fid:
        get_object_or_404(WorkItem, pk=fid, workspace=ws)
    ws.last_focus_id = fid
    ws.save(update_fields=["last_focus_id", "updated_at"])
    return Response({"focus_id": str(fid) if fid else None})


@api_view(["POST"])
@permission_classes(GRAPH_PERMS)
@transaction.atomic
def capture_view(request):
    """Always returns a draft. Never writes a work item."""
    ws = _workspace(request.user)
    ser = CaptureSerializer(data=request.data)
    ser.is_valid(raise_exception=True)
    key = ser.validated_data.get("idempotency_key") or ""
    values = ser.validated_data
    capture_request = {
        "title": values.get("title") or "",
        "transcript": values.get("transcript") or "",
        "focus_id": str(values["focus_id"]) if values.get("focus_id") else None,
        "due_on": values["due_on"].isoformat() if values.get("due_on") else None,
        "planned_on": values["planned_on"].isoformat() if values.get("planned_on") else None,
        "remind_time": values["remind_time"].isoformat() if values.get("remind_time") else None,
    }
    capture_hash = request_fingerprint(capture_request)
    if key:
        # The queue retries this request after network loss. Keep the identity on
        # the expiring Draft itself so capture retries do not create extra drafts
        # or retain sensitive response bodies in the long-lived idempotency ledger.
        ws = Workspace.objects.select_for_update().get(pk=ws.pk)
        existing = Draft.objects.filter(
            workspace=ws, kind=Draft.KIND_CAPTURE, idempotency_key=key
        ).first()
        if existing:
            if existing.provenance.get("capture_idempotency_hash") != capture_hash:
                return Response(IDEMPOTENCY_CONFLICT, status=status.HTTP_409_CONFLICT)
            request._request._decision_code_facts = existing.provenance.get("capture_decision", {})
            return Response({
                "draft_id": str(existing.id),
                "proposal": existing.payload,
                "expires_at": existing.expires_at.isoformat(),
                "decision": decision_summary(existing),
            })
    focus = ser.validated_data.get("focus_id")
    focus_s = str(focus) if focus else None
    focus_title = None
    if focus:
        parent = WorkItem.objects.filter(workspace=ws, id=focus).only("title").first()
        if parent:
            focus_title = parent.title
    decision_trace = {}
    from planning.task_schedules import personal_dates_enabled
    proposed = classify_capture(
        ser.validated_data.get("title") or "",
        focus_id=focus_s,
        focus_title=focus_title,
        transcript=ser.validated_data.get("transcript") or None,
        due_on=ser.validated_data.get("due_on"),
        planned_on=ser.validated_data.get("planned_on"),
        personal_dates=personal_dates_enabled(ws),
        decision_trace=decision_trace,
    )
    request._request._decision_code_facts = decision_trace
    raw = ser.validated_data.get("transcript") or ser.validated_data.get("title")
    ttl = timedelta(days=getattr(settings, "TRANSCRIPT_TTL_DAYS", 14))
    TranscriptSnippet.objects.create(
        workspace=ws,
        text=raw,
        expires_at=timezone.now() + ttl,
    )
    draft = _make_draft(ws, Draft.KIND_CAPTURE, proposed, request=request)
    draft.provenance = {**draft.provenance, "capture_decision": decision_trace}
    if key:
        draft.idempotency_key = key
        draft.provenance = {**draft.provenance, "capture_idempotency_hash": capture_hash}
    draft.save(update_fields=["idempotency_key", "provenance"])
    record_product_event(
        ws,
        "brain_dump_submitted",
        event_key=f"brain_dump_submitted:{draft.pk}",
        entity_type="draft",
        entity_id=draft.pk,
        properties={
            "source": "capture",
            "had_due_date": bool(ser.validated_data.get("due_on")),
            "used_voice": bool(ser.validated_data.get("transcript")),
        },
        request=request,
    )
    return Response(
        {"draft_id": str(draft.id), "proposal": draft.payload, "expires_at": draft.expires_at.isoformat(), "decision": decision_summary(draft)}
    )


@api_view(["POST"])
@permission_classes(GRAPH_PERMS)
def coach_view(request):
    ws = _workspace(request.user)
    ser = CoachSerializer(data=request.data)
    ser.is_valid(raise_exception=True)
    okr_level = ser.validated_data.get("okr_level")
    is_project = ser.validated_data.get("is_project") or False
    if not should_coach(okr_level=okr_level, is_project=is_project):
        return Response(
            {"detail": "مربی فقط برای هدف، معیار، یا پروژه است."},
            status=status.HTTP_400_BAD_REQUEST,
        )
    result = coach_high_level(
        ser.validated_data["title"], okr_level=okr_level, is_project=is_project, workspace=ws
    )
    payload = {**result, "parent_id": str(ser.validated_data["parent_id"]) if ser.validated_data.get("parent_id") else None}
    draft = _make_draft(ws, Draft.KIND_COACH, payload, request=request)
    return Response(
        {
            "draft_id": str(draft.id),
            "proposal": draft.payload,
            "expires_at": draft.expires_at.isoformat(),
            "decision": decision_summary(draft),
        }
    )


@api_view(["POST"])
@permission_classes(GRAPH_PERMS)
@transaction.atomic
def apply_draft_view(request, pk):
    ws = _workspace(request.user)
    ws = Workspace.objects.select_for_update().get(pk=ws.pk)
    draft = get_object_or_404(Draft.objects.select_for_update(), pk=pk, workspace=ws)
    ser = ApplyDraftSerializer(data=request.data)
    ser.is_valid(raise_exception=True)
    key = ser.validated_data.get("idempotency_key") or ""
    accepted = {**draft.payload, **(ser.validated_data.get("accepted") or {})}
    fingerprint, replay = replay_or_lock(ws, "draft.apply", key, accepted)
    if replay:
        return replay
    if key:
        # Compatibility with keys written by releases before the response ledger.
        # Old rows have no payload hash, so only replay an unchanged stored proposal.
        existing = Draft.objects.filter(
            workspace=ws, idempotency_key=key, applied_at__isnull=False
        ).select_related("applied_item").first()
        if existing:
            if accepted != existing.payload:
                return Response(IDEMPOTENCY_CONFLICT, status=409)
            if existing.applied_item_id:
                response = Response(
                    WorkItemSerializer(existing.applied_item, context=_item_context(ws)).data
                )
            else:
                response = Response({"ok": True, "already_applied": True})
            return remember_response(ws, "draft.apply", key, fingerprint, response)

    if draft.applied_at and draft.applied_item_id:
        response = Response(
            WorkItemSerializer(draft.applied_item, context=_item_context(ws)).data
        )
        if key:
            return remember_response(ws, "draft.apply", key, fingerprint, response)
        return response
    if draft.applied_at:
        response = Response({"ok": True, "already_applied": True})
        if key:
            return remember_response(ws, "draft.apply", key, fingerprint, response)
        return response

    if draft.is_expired():
        return Response(
            {"detail": "پیشنهاد منقضی شد. دوباره طبقه‌بندی کنید.", "expired": True},
            status=status.HTTP_409_CONFLICT,
        )

    if zone := draft.payload.get("schedule_zone"):
        from graph.dates import local_now
        now = local_now()
        fields = draft.payload.get("fields", draft.payload)
        day = fields.get("planned_on") or fields.get("due_on")
        alarm = fields.get("remind_time")
        if (str(now.tzinfo) != zone or accepted != draft.payload
                or (alarm and (day, alarm) <= (now.date().isoformat(), now.strftime("%H:%M")))):
            return Response({"detail": "زمان این پیشنهاد دیگر معتبر نیست. لطفاً آن را رد کنید و زمان تازه‌ای بگویید."}, status=409)

    decision = decision_summary(draft)
    if decision and decision.get("code_blocked") and not _user_repaired_draft(draft, ser.validated_data.get("accepted") or {}):
        return Response({"detail": "پیشنهاد معتبر نیست؛ بخش نامعتبر را اصلاح کنید یا درخواست تازه‌ای بسازید.", "code": "decision_code_blocked", "decision": decision}, status=409)
    if decision and (not decision.get("shadow") or decision.get("code_blocked")) and decision.get("mode") in {"hold", "ask_user"} and not ser.validated_data.get("resolve_decision"):
        return Response({"detail": decision.get("clarification_question"), "code": "decision_resolution_required", "decision": decision}, status=409)

    if draft.kind == Draft.KIND_GOAL_SUGGESTION:
        if not is_feature_enabled(ws, "goal_suggestions"):
            return Response({"detail": "این قابلیت فعلاً فعال نیست.", "code": "feature_disabled"}, status=409)
        # Quiet suggestions have a deliberately tiny apply surface: one existing
        # task reparented to one existing initiative after a fresh revision check.
        if set(accepted) - {"action", "child_id", "parent_id", "confidence", "reason", "source"}:
            return Response({"detail": "این پیشنهاد فقط اتصال کار به ابتکار عمل را پشتیبانی می‌کند.", "code": "proposal_invalid"}, status=409)
        child_id = str(draft.payload.get("child_id") or "")
        parent_id = str(draft.payload.get("parent_id") or "")
        if accepted.get("action") != "reparent" or str(accepted.get("child_id")) != child_id or str(accepted.get("parent_id")) != parent_id:
            return Response({"detail": "شناسهٔ پیشنهاد تغییر کرده است.", "code": "proposal_invalid"}, status=409)
        for metadata_key in ("confidence", "reason", "source"):
            if accepted.get(metadata_key) != draft.payload.get(metadata_key):
                return Response({"detail": "جزئیات پیشنهاد تغییر کرده است.", "code": "proposal_invalid"}, status=409)
        child = WorkItem.objects.select_for_update().filter(pk=child_id, workspace=ws, okr_level=WorkItem.OKR_TASK, status__in=WorkItem.STATUS_ACTIVE, parent__isnull=True).first()
        parent = WorkItem.objects.select_for_update().filter(pk=parent_id, workspace=ws, okr_level=WorkItem.OKR_INITIATIVE, status__in=WorkItem.STATUS_ACTIVE).first()
        if child is None or parent is None or child.updated_at.isoformat() != draft.source_revisions.get(child_id) or parent.updated_at.isoformat() != draft.source_revisions.get(parent_id):
            return Response({"detail": "کار یا مسیر از زمان پیشنهاد تغییر کرده است.", "code": "stale_revision"}, status=409)
        ancestor_ids = [ancestor_id for ancestor_id in draft.source_revisions if ancestor_id not in {child_id, parent_id}]
        ancestors = {
            str(ancestor.pk): ancestor
            for ancestor in WorkItem.objects.select_for_update().filter(pk__in=ancestor_ids, workspace=ws)
        }
        for ancestor_id in ancestor_ids:
            revision = draft.source_revisions[ancestor_id]
            ancestor = ancestors.get(ancestor_id)
            if ancestor is None or ancestor.updated_at.isoformat() != revision or ancestor.status not in WorkItem.STATUS_ACTIVE:
                return Response({"detail": "زنجیرهٔ هدف از زمان پیشنهاد تغییر کرده است.", "code": "stale_revision"}, status=409)
        from .hierarchy import can_attach
        if not can_attach(child.okr_level, parent.okr_level) or child.would_cycle(parent):
            return Response({"detail": "این اتصال مجاز نیست.", "code": "invalid_hierarchy"}, status=409)
        child.parent = parent
        child.save(update_fields=["parent", "updated_at"])
        draft.applied_at = timezone.now()
        draft.applied_item = child
        draft.idempotency_key = key
        draft.save(update_fields=["applied_at", "applied_item", "idempotency_key"])
        _record_draft_accepted(ws, draft, accepted, request=request)
        response = Response(WorkItemSerializer(child, context=_item_context(ws)).data)
        return remember_response(ws, "draft.apply", key, fingerprint, response)

    if draft.kind == Draft.KIND_GOAL_BREAKDOWN:
        if not is_feature_enabled(ws, "task_decomposition"):
            return Response({"detail": "این قابلیت فعلاً فعال نیست.", "code": "feature_disabled"}, status=409)
        allowed_top = {"action", "parent_id", "parent_level", "child_level", "children", "reason"}
        if set(accepted) - allowed_top:
            return Response({"detail": "این پیشنهاد فقط ساخت یک لایهٔ مستقیم را پشتیبانی می‌کند.", "code": "proposal_invalid"}, status=409)
        for field in ("action", "parent_id", "parent_level", "child_level", "reason"):
            if accepted.get(field) != draft.payload.get(field):
                return Response({"detail": "جزئیات پیشنهاد تغییر کرده است.", "code": "proposal_invalid"}, status=409)
        try:
            children = sanitize_children(accepted.get("children"), level=str(draft.payload.get("child_level") or ""))
        except GoalBreakdownError as exc:
            return Response({"detail": exc.detail, "code": "proposal_invalid"}, status=409)
        parent_id = str(draft.payload.get("parent_id") or "")
        parent = WorkItem.objects.select_for_update().filter(
            workspace=ws,
            pk=parent_id,
            okr_level=draft.payload.get("parent_level"),
            status__in=WorkItem.STATUS_ACTIVE,
        ).first()
        if parent is None or parent.updated_at.isoformat() != draft.source_revisions.get(parent_id):
            return Response({"detail": "کارت والد از زمان پیشنهاد تغییر کرده است.", "code": "stale_revision"}, status=409)
        created = []
        for child in children:
            data = {
                "title": child["title"],
                "okr_level": draft.payload["child_level"],
                "parent_id": str(parent.pk),
            }
            data.update({key: value for key, value in child.items() if key != "title"})
            data = apply_level_defaults(data)
            serializer = WorkItemSerializer(data=data, context=_item_context(ws))
            serializer.is_valid(raise_exception=True)
            created.append(serializer.save())
        draft.applied_at = timezone.now()
        draft.applied_item = created[-1]
        draft.idempotency_key = key
        draft.save(update_fields=["applied_at", "applied_item", "idempotency_key"])
        _record_draft_accepted(ws, draft, accepted, request=request)
        response = Response({
            "items": WorkItemSerializer(created, many=True, context=_item_context(ws)).data,
            "parent_id": parent_id,
            "applied": True,
        }, status=status.HTTP_201_CREATED)
        return remember_response(ws, "draft.apply", key, fingerprint, response)

    if draft.kind == Draft.KIND_DECOMPOSITION:
        return Response(
            {"detail": "این پیشنهاد فقط از مسیر تأیید خرد کردن کار اعمال می‌شود.", "code": "decomposition_apply_required"},
            status=status.HTTP_409_CONFLICT,
        )

    if draft.schema_version != 1:
        return Response(
            {"detail": "نسخهٔ این پیشنهاد پشتیبانی نمی‌شود.", "code": "proposal_invalid"},
            status=status.HTTP_409_CONFLICT,
        )
    if draft.kind in {Draft.KIND_ATTACH, Draft.KIND_ONBOARDING} and draft.source_revisions:
        current_revisions = {
            str(row["id"]): row["updated_at"].isoformat()
            for row in WorkItem.objects.select_for_update()
            .filter(workspace=ws)
            .values("id", "updated_at")
        }
        if current_revisions != draft.source_revisions:
            return Response(
                {"detail": "ساختار از زمان پیشنهاد تغییر کرده است. دوباره پیشنهاد بگیرید.", "code": "stale_revision"},
                status=status.HTTP_409_CONFLICT,
            )

    if draft.kind in {Draft.KIND_WEEKLY_ADJUSTMENT, Draft.KIND_EXPERIMENT}:
        from planning.advanced_services import (
            apply_experiment_draft,
            apply_weekly_adjustments_draft,
            experiment_data,
        )
        from planning.services import PlanningMutationError as PlanningDraftError

        try:
            with transaction.atomic():
                if draft.kind == Draft.KIND_EXPERIMENT:
                    experiment = apply_experiment_draft(ws, request.user, draft, accepted)
                    created = draft.payload.get("action") == "create_strategy_experiment"
                    result = {"experiment": experiment_data(experiment), "created": created}
                    created_status = status.HTTP_201_CREATED if created else status.HTTP_200_OK
                else:
                    adjustments = apply_weekly_adjustments_draft(
                        ws, request.user, draft, accepted, request=request
                    )
                    result = {"adjustments": adjustments, "created": False}
                    created_status = status.HTTP_200_OK
                draft.applied_at = timezone.now()
                draft.idempotency_key = key
                draft.save(update_fields=["applied_at", "idempotency_key"])
                _record_draft_accepted(ws, draft, accepted, request=request)
                record_product_event(
                    ws,
                    "experiment_proposed" if draft.kind == Draft.KIND_EXPERIMENT else "weekly_adjustment_applied",
                    event_key=f"draft_applied:{draft.pk}",
                    entity_type="draft",
                    entity_id=draft.pk,
                    properties={"source": _draft_analytics_source(draft.kind), "accepted": True},
                    request=request,
                )
                response = Response({"ok": True, "applied": True, **result}, status=created_status)
                return remember_response(ws, "draft.apply", key, fingerprint, response)
        except PlanningDraftError as exc:
            return Response({"detail": exc.detail, "code": exc.code}, status=exc.status_code)

    if draft.kind in {Draft.KIND_ATTACH, Draft.KIND_ONBOARDING}:
        ops = accepted.get("ops") or []
        try:
            if draft.kind == Draft.KIND_ONBOARDING:
                from onboarding.models import OnboardingSession
                from onboarding.proposals import sanitize_onboarding_ops

                session = OnboardingSession.objects.select_for_update().filter(
                    workspace=ws,
                    status=OnboardingSession.STATUS_IN_PROGRESS,
                ).first()
                focus_id = str(accepted.get("focus_id") or draft.payload.get("focus_id") or "")
                if session is None or str(session.focus_objective_id) != focus_id:
                    return Response(
                        {"detail": "وضعیت راه‌اندازی تغییر کرده است. دوباره بررسی کنید.", "code": "stale_revision"},
                        status=status.HTTP_409_CONFLICT,
                    )
                ops = sanitize_onboarding_ops(
                    ops, workspace=ws, focus_id=focus_id, brain_dump=session.brain_dump
                )
            else:
                child_id = str(accepted.get("child_id") or draft.payload.get("child_id") or "")
                if child_id != str(draft.payload.get("child_id")) or accepted.get("parent_id") != draft.payload.get("parent_id"):
                    raise AttachError("انتخاب اولیهٔ کودک و والد تغییر کرده است.")
                ops = sanitize_ops(ops, ws=ws, child_id=child_id, target_parent_id=draft.payload.get("parent_id"))
            item = apply_batch(ws, ops)
        except AttachError as exc:
            return Response({"detail": exc.detail}, status=exc.status)
        draft.applied_at = timezone.now()
        draft.applied_item = item
        draft.idempotency_key = key
        draft.save(update_fields=["applied_at", "applied_item", "idempotency_key"])
        if draft.kind == Draft.KIND_ONBOARDING:
            session.proposal_draft = None
            session.step = OnboardingSession.STEP_COMMITMENT
            session.save(update_fields=["proposal_draft", "step", "updated_at"])
        _record_draft_accepted(ws, draft, accepted, request=request)
        record_product_event(
            ws,
            "hierarchy_draft_applied",
            event_key=f"hierarchy_draft_applied:{draft.pk}",
            entity_type="draft",
            entity_id=draft.pk,
            properties={
                "source": "onboarding" if draft.kind == Draft.KIND_ONBOARDING else "hierarchy",
                "accepted": True,
                "edit_count": min(sum(draft.payload.get(key) != accepted.get(key) for key in set(draft.payload) | set(accepted)), 100),
            },
            request=request,
        )
        if item:
            response = Response(
                WorkItemSerializer(item, context=_item_context(ws)).data,
                status=status.HTTP_201_CREATED,
            )
        else:
            response = Response({"ok": True, "applied": True})
        return remember_response(ws, "draft.apply", key, fingerprint, response)
    if draft.kind == Draft.KIND_PRIORITIZE:
        order = accepted.get("order") or []
        for i, item_id in enumerate(order):
            WorkItem.objects.filter(workspace=ws, pk=item_id).update(user_pin_rank=i)
        draft.applied_at = timezone.now()
        draft.idempotency_key = key
        draft.save(update_fields=["applied_at", "idempotency_key"])
        _record_draft_accepted(ws, draft, accepted, request=request)
        response = Response({"ok": True, "pinned": len(order)})
        return remember_response(ws, "draft.apply", key, fingerprint, response)

    if draft.payload.get("action") == "set_preference":
        if accepted.get("action") != "set_preference":
            return Response({"detail": "نوع پیشنهاد را نمی‌توان تغییر داد."}, status=400)
        try:
            preference = set_pref(ws, str(accepted.get("key") or ""), str(accepted.get("value") or ""))
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=400)
        draft.applied_at = timezone.now()
        draft.idempotency_key = key
        draft.save(update_fields=["applied_at", "idempotency_key"])
        _record_draft_accepted(ws, draft, accepted, request=request)
        return remember_response(ws, "draft.apply", key, fingerprint, Response({"ok": True, "key": preference.key, "value": preference.value}))

    if accepted.get("action") == "set_preference":
        return Response({"detail": "این پیش‌نویس برای تغییر تنظیمات نیست."}, status=400)

    if draft.kind == Draft.KIND_MEMORY or accepted.get("action") == "memory":
        content = (accepted.get("content") or "").strip()[:MEMORY_CONTENT_MAX]
        if not content:
            return Response({"detail": "متن حافظه خالی است."}, status=400)
        mem = Memory.objects.create(
            workspace=ws,
            content=content,
            memory_class=Memory.CLASS_STATED,
            status=Memory.STATUS_ACTIVE,
            source="confirmed_draft",
            confidence=1.0,
        )
        draft.applied_at = timezone.now()
        draft.idempotency_key = key
        draft.save(update_fields=["applied_at", "idempotency_key"])
        _record_draft_accepted(ws, draft, accepted, request=request)
        response = Response(
            {
                "ok": True,
                "memory": {
                    "id": str(mem.id),
                    "content": mem.content,
                    "memory_class": mem.memory_class,
                },
            },
            status=status.HTTP_201_CREATED,
        )
        return remember_response(ws, "draft.apply", key, fingerprint, response)

    if accepted.get("action") == "set_current":
        item_id = accepted.get("item_id")
        item = get_object_or_404(WorkItem, pk=item_id, workspace=ws)
        value = accepted.get("metric_current")
        if value is None:
            return Response({"detail": "metric_current لازم است."}, status=400)
        item.metric_current = value
        item.metric_current_changed_at = timezone.now()
        item.save(update_fields=["metric_current", "metric_current_changed_at", "updated_at"])
        draft.applied_at = timezone.now()
        draft.applied_item = item
        draft.idempotency_key = key
        draft.save(update_fields=["applied_at", "applied_item", "idempotency_key"])
        _record_draft_accepted(ws, draft, accepted, request=request)
        response = Response(WorkItemSerializer(item, context=_item_context(ws)).data)
        return remember_response(ws, "draft.apply", key, fingerprint, response)

    if accepted.get("action") == "patch":
        item_id = accepted.get("item_id")
        item = get_object_or_404(WorkItem.objects.select_for_update(), pk=item_id, workspace=ws)
        if any(item.revision != draft.payload[key] for key in ("note_revision", "schedule_revision") if key in draft.payload):
            return Response({"detail": "این مورد بعد از پیشنهاد تغییر کرده است. پیش‌نویس را رد کنید و دوباره بخواهید."}, status=409)
        fields = accepted.get("fields") or {}
        allowed = {
            "title",
            "body",
            "status",
            "due_on",
            "planned_on",
            "remind_basis",
            "defer_on",
            "remind_time",
            "recurrence",
            "start_on",
            "end_on",
            "theme",
            "priority",
            "okr_status",
            "importance",
            "urgency",
            "metric_target",
            "metric_unit",
        }
        data = {k: fields[k] for k in allowed if k in fields}
        if "metric_current" in fields:
            return Response(
                {"detail": "فعلی فقط با تأیید جدا و مسیر current نوشته می‌شود."},
                status=400,
            )
        item_ser = WorkItemSerializer(
            item, data=data, partial=True, context=_item_context(ws)
        )
        item_ser.is_valid(raise_exception=True)
        item_ser.save()
        draft.applied_at = timezone.now()
        draft.applied_item = item
        draft.idempotency_key = key
        draft.save(update_fields=["applied_at", "applied_item", "idempotency_key"])
        _record_draft_accepted(ws, draft, accepted, request=request)
        response = Response(item_ser.data)
        return remember_response(ws, "draft.apply", key, fingerprint, response)

    try:
        item = _create_item_from_accepted(ws, accepted)
    except ValueError as exc:
        return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
    draft.applied_at = timezone.now()
    draft.applied_item = item
    draft.idempotency_key = key
    draft.save(update_fields=["applied_at", "applied_item", "idempotency_key"])
    _record_draft_accepted(ws, draft, accepted, request=request)
    suggestion = None
    autofill = None
    if draft.kind == Draft.KIND_CAPTURE:
        # Capture defaults are code defaults, not explicit user instructions.
        provenance = {key: {'source': 'code_default'} for key in item.field_provenance}
        for field in ('title', 'body'):
            provenance[field] = {'source': 'user'}
        trace = draft.provenance.get('capture_decision', {})
        if trace.get('date_source') in {'text', 'calendar', 'explicit_deadline'}:
            provenance['due_on'] = {'source': 'user'}
        if 'planned_on' in accepted:
            provenance['planned_on'] = {'source': 'user' if trace.get('date_source') != 'default' else 'code_default'}
        item.field_provenance = provenance
        item.save(update_fields=['field_provenance'])
        try:
            from automation.services import create_autofill_job
            with transaction.atomic():
                job = create_autofill_job(workspace=ws, user=request.user, item=item, event_id=str(draft.pk))
                if job:
                    autofill = {"job_id": str(job.pk), "status": job.status}
        except Exception:
            # Capture remains successful; automation is optional post-save work.
            autofill = None
    if draft.kind == Draft.KIND_CAPTURE and item.okr_level == WorkItem.OKR_TASK and item.parent_id is None:
        try:
            with transaction.atomic():
                suggestion = request_goal_suggestion(workspace=ws, task=item, source="capture")
        except Exception:
            # Suggestions are optional post-capture work; never roll back the task.
            suggestion = None
    response = Response(
        {**WorkItemSerializer(item, context=_item_context(ws)).data, **({"goal_suggestion": suggestion} if suggestion else {}), **({"autofill": autofill} if autofill else {})},
        status=status.HTTP_201_CREATED,
    )
    return remember_response(ws, "draft.apply", key, fingerprint, response)


@api_view(["POST"])
@permission_classes(GRAPH_PERMS)
@transaction.atomic
def pins_view(request):
    ws = _workspace(request.user)
    items = request.data.get("pins") or []
    ser = PinSerializer(data=items, many=True)
    ser.is_valid(raise_exception=True)
    for row in ser.validated_data:
        WorkItem.objects.filter(workspace=ws, pk=row["item_id"]).update(
            user_pin_rank=row["rank"]
        )
    return Response({"ok": True})


@api_view(["GET"])
@permission_classes(GRAPH_PERMS)
def reminders_view(request):
    ws = _workspace(request.user)
    profile = getattr(request.user, "profile", None)
    rows = build_reminders(ws, profile)
    device_id = request.query_params.get("device_id")
    try:
        device_uuid = uuid.UUID(device_id) if device_id else None
    except (ValueError, AttributeError):
        device_uuid = None
    active_device = None
    if device_uuid:
        active_device = WebPushSubscription.objects.filter(
            user=request.user, device_id=device_uuid, enabled=True
        ).first()
    server_deliveries = {}
    daily_delivery = None
    if active_device:
        try:
            profile_zone = ZoneInfo(profile.timezone) if profile else ZoneInfo(settings.TIME_ZONE)
        except (ValueError, ZoneInfoNotFoundError):
            profile_zone = ZoneInfo(settings.TIME_ZONE)
        profile_local_day = timezone.now().astimezone(profile_zone).date()
        daily_delivery = DailyPushDelivery.objects.filter(
            workspace=ws,
            subscription=active_device,
            local_date=profile_local_day,
            delivery_kind=DailyPushDelivery.KIND_MORNING_DIGEST,
            status__in=[
                DailyPushDelivery.STATUS_SCHEDULED,
                DailyPushDelivery.STATUS_SENDING,
                DailyPushDelivery.STATUS_SENT,
                DailyPushDelivery.STATUS_UNKNOWN,
            ],
        ).order_by("-created_at").first()
        # Only today's due-day reminder covers today's row. An older day's row (the item moved)
        # or a follow-up used to hide the in-app reminder although nothing was sent for today.
        for delivery in ItemPushDelivery.objects.filter(
            workspace=ws,
            subscription__user=request.user,
            subscription__device_id=device_uuid,
            subscription__enabled=True,
            source_local_date=profile_local_day,
            event_kind__in=ItemPushDelivery.BASE_EVENTS,
            status__in=[
                ItemPushDelivery.STATUS_SCHEDULED,
                ItemPushDelivery.STATUS_SENDING,
                ItemPushDelivery.STATUS_SENT,
                ItemPushDelivery.STATUS_UNKNOWN,
            ],
        ).order_by("-source_local_date", "-created_at"):
            server_deliveries.setdefault(str(delivery.work_item_id), {
                "delivery_id": str(delivery.id),
                "source_local_date": delivery.source_local_date.isoformat(),
                "event_kind": delivery.event_kind,
                "status": delivery.status,
                "planned_for": delivery.planned_for.isoformat(),
            })
    for row in rows:
        if row.get("work_item_id") in server_deliveries:
            row["server_delivery"] = server_deliveries[row["work_item_id"]]
        elif daily_delivery and row.get("kind") in {"due_today", "overdue", "kr_stale", "weekly_review"}:
            row["server_delivery"] = {
                "delivery_id": str(daily_delivery.id),
                "source_local_date": daily_delivery.local_date.isoformat(),
                "event_kind": daily_delivery.delivery_kind,
                "status": daily_delivery.status,
                "planned_for": daily_delivery.planned_for.isoformat() if daily_delivery.planned_for else None,
            }
    return Response({
        "reminders": rows,
        "jalali_today": jalali_pretty(local_today()),
        "delivery_capabilities": {
            "device_id": str(device_uuid) if device_uuid else None,
            "scheduled_items": bool(
                active_device
                and request.user.is_active
                and profile
                and profile.daily_push_enabled
                and vapid_configuration_ready()
                and is_feature_enabled(ws, "web_push")
                and is_feature_enabled(ws, "scheduled_item_push")
            ),
            "morning_digest": bool(
                active_device
                and request.user.is_active
                and profile
                and profile.daily_push_enabled
                and profile.morning_digest_enabled
                and vapid_configuration_ready()
                and is_feature_enabled(ws, "web_push")
            ),
            "night_summary": bool(
                active_device
                and request.user.is_active
                and profile
                and profile.daily_push_enabled
                and profile.night_summary_enabled
                and vapid_configuration_ready()
                and is_feature_enabled(ws, "web_push")
            ),
        },
    })


@api_view(["GET"])
@permission_classes(GRAPH_PERMS)
def calendar_view(request):
    ws = _workspace(request.user)
    import jdatetime
    from planning.task_schedules import planned_day
    from .stats import day_stats

    today = local_today()
    j = jdatetime.date.fromgregorian(date=today)
    try:
        year = int(request.query_params.get("year") or j.year)
        month = int(request.query_params.get("month") or j.month)
        if not (1 <= month <= 12 and 1200 <= year <= 1600):
            raise ValueError
    except (TypeError, ValueError):
        return Response({"detail": "ماه یا سال تقویم نامعتبر است.", "code": "calendar_invalid"}, status=400)
    grid = month_grid(year, month)
    days = [cell for cell in grid["cells"] if cell]
    start = date.fromisoformat(days[0]["gregorian"])
    end = date.fromisoformat(days[-1]["gregorian"])
    tz = timezone.get_current_timezone()
    start_at = timezone.make_aware(datetime.combine(start, datetime.min.time()), tz)
    end_at = timezone.make_aware(datetime.combine(end + timedelta(days=1), datetime.min.time()), tz)
    # Only this month's rows, serialized once (the per-cell serializer cost ~4 queries a row).
    items = list(_annotated_items(ws).filter(
        Q(due_on__range=(start, end)) | Q(task_schedule__planned_on__range=(start, end))
        | Q(completed_at__gte=start_at, completed_at__lt=end_at)
    ).distinct())
    data = {row["id"]: row for row in WorkItemSerializer(items, many=True, context=_item_context(ws)).data}
    by_day: dict[str, list] = {}
    for item in items:
        for day in {day for day in (item.due_on, planned_day(item)) if day}:
            by_day.setdefault(day.isoformat(), []).append(item)
    stats = day_stats(ws, start, end, today)
    for cell in grid["cells"]:
        if not cell:
            continue
        iso = cell["gregorian"]
        day_items = by_day.get(iso, [])
        row = stats.get(iso) or {}
        cell["items"] = [data[str(i.pk)] for i in day_items]
        # The rows behind the cell's completion count, from the same counting pass.
        cell["done_items"] = [data[pk] for pk in row.get("done_ids", []) if pk in data]
        cell["count"] = len(day_items)
        cell["open_count"] = row.get("open", 0) + row.get("missed", 0)
        cell["done_count"] = row.get("on_time", 0) + row.get("late", 0) + row.get("unknown", 0)
        zero = {"on_time": 0, "late": 0, "open": 0, "missed": 0, "stopped": 0, "unknown": 0, "done": 0}
        cell["stats"] = {**zero, **{key: value for key, value in row.items() if not key.endswith("_ids")}}
    return Response(grid)


@api_view(["GET"])
@permission_classes(GRAPH_PERMS)
def stats_view(request):
    """Bounded aggregates for the weekly review and routine strips (same counting path as the calendar)."""
    from .stats import MAX_RANGE_DAYS, day_stats, routine_strips, week_summary

    ws = _workspace(request.user)
    today = local_today()
    try:
        start = date.fromisoformat(request.query_params.get("from") or (today - timedelta(days=13)).isoformat())
        end = date.fromisoformat(request.query_params.get("to") or today.isoformat())
    except ValueError:
        return Response({"detail": "بازهٔ تاریخ نامعتبر است.", "code": "stats_range_invalid"}, status=400)
    if end < start or (end - start).days > MAX_RANGE_DAYS:
        return Response({"detail": "بازهٔ تاریخ نامعتبر است.", "code": "stats_range_invalid"}, status=400)
    return Response({
        "today": today.isoformat(),
        "zone": str(timezone.get_current_timezone()),
        "from": start.isoformat(),
        "to": end.isoformat(),
        "days": day_stats(ws, start, end, today),
        "routines": routine_strips(ws, today),
        "week": week_summary(ws, today),
    })


@api_view(["GET"])
@permission_classes(GRAPH_PERMS)
def workspace_view(request):
    ws = _workspace(request.user)
    return Response(
        {
            "id": str(ws.id),
            "name": ws.name,
            "installed_packs": ws.installed_packs,
            "focus_id": str(ws.last_focus_id) if ws.last_focus_id else None,
        }
    )


@api_view(["GET"])
@permission_classes(GRAPH_PERMS)
def catalog_view(request):
    return Response(public_catalog())


@api_view(["GET"])
@permission_classes(GRAPH_PERMS)
def coach_session_view(request):
    ws = _workspace(request.user)
    pending = pending_draft(ws)
    data = session_payload(ws, pending)
    data["catalog"] = public_catalog()
    return Response(data)


@api_view(["POST"])
@permission_classes(GRAPH_PERMS)
def coach_say_view(request):
    ws = _workspace(request.user)
    ser = SaySerializer(data=request.data)
    ser.is_valid(raise_exception=True)
    text = ser.validated_data.get("text") or ""
    chip = ser.validated_data.get("chip") or "create"
    if text.strip():
        ttl = timedelta(days=getattr(settings, "TRANSCRIPT_TTL_DAYS", 14))
        TranscriptSnippet.objects.create(
            workspace=ws,
            text=text.strip(),
            expires_at=timezone.now() + ttl,
        )
    result = handle_say(ws, text=text, chip=chip, make_draft=_make_draft)
    return Response(result)


@api_view(["GET"])
@permission_classes(GRAPH_PERMS)
def coach_realtime_ice_view(request):
    """ICE servers for the live voice call: our TURN relay with credentials that expire on their own."""
    response = Response(ice_servers_for(request.user.pk))
    response["Cache-Control"] = "no-store"
    return response


@api_view(["POST"])
@permission_classes(GRAPH_PERMS)
def coach_realtime_view(request):
    """Browser SDP offer → OpenAI Realtime answer. Key never leaves the server."""
    ws = _workspace(request.user)
    ser = RealtimeOfferSerializer(data=request.data)
    ser.is_valid(raise_exception=True)
    offer = ser.validated_data["sdp"]
    with transaction.atomic():
        Workspace.objects.select_for_update().get(pk=ws.pk)
        if IdempotencyRecord.objects.filter(workspace=ws, operation="live.delegate", completed_at__isnull=True).exists():
            return Response({"detail": "نتیجهٔ درخواست قبلی هنوز روشن نیست؛ پیش‌نویس‌ها را بررسی کنید و کمی بعد دوباره تلاش کنید.", "code": "live_delivery_unconfirmed"}, status=409)
        if pending_draft(ws):
            return Response({"detail": "ابتدا پیش‌نویس منتظر تأیید را بررسی کنید.", "code": "draft_pending"}, status=409)
    if not getattr(settings, "OPENAI_API_KEY", ""):
        return Response(
            {"detail": "گفتگوی زنده روی سرور تنظیم نشده."},
            status=status.HTTP_503_SERVICE_UNAVAILABLE,
        )
    chip = ser.validated_data.get("chip") or "create"
    pending = pending_draft(ws)
    interview_id = ser.validated_data.get('interview_session_id')
    if interview_id:
        from interviews.live import interview_live_context
        from interviews.services import InterviewError
        from .coach import _prefs_map, DEFAULT_VOICE, DEFAULT_THINKING
        try:
            voice_context = interview_live_context(ws, interview_id)
        except InterviewError as error:
            return Response({'detail': 'این مصاحبه آمادهٔ گفتگوی زنده نیست.', 'code': error.code}, status=error.status)
        prefs = _prefs_map(ws)
        payload = {'interview': voice_context, 'prefs': {
            'realtime_voice': voice_context.get('voice') or prefs.get('realtime_voice', DEFAULT_VOICE),
            'realtime_thinking': prefs.get('realtime_thinking', DEFAULT_THINKING),
        }}
    else:
        payload = session_payload(ws, pending)
    started = time.perf_counter()
    requested_model = getattr(settings, "OPENAI_REALTIME_MODEL", "gpt-live-1.1")
    try:
        exchange = exchange_sdp(
            offer,
            user_id=request.user.pk,
            voice=payload["prefs"]["realtime_voice"],
            thinking=payload["prefs"]["realtime_thinking"],
            chip=chip,
            session=payload,
            hold=bool(pending),
            return_result=True,
        )
    except RealtimeError as e:
        record_usage_event(user=request.user, workspace=ws, provider="openai", service="realtime", model=requested_model,
                           requested_model=requested_model, request_id=f"live-start-{uuid.uuid4()}", decision_key="live.session",
                           status="failed", error_code="insufficient_quota" if e.ai_unavailable else "provider_error",
                           call_duration_ms=round((time.perf_counter() - started) * 1000))
        if e.ai_unavailable:
            return Response(ai_unavailable_payload(), status=503)
        return Response({"detail": e.detail}, status=e.status)
    if isinstance(exchange, str):
        exchange = RealtimeExchange(sdp=exchange)
    if exchange.session_id:
        start_realtime_usage(
            user=request.user,
            workspace=ws,
            model=exchange.model or getattr(settings, "OPENAI_REALTIME_MODEL", "gpt-live-1.1"),
            session_id=exchange.session_id,
            requested_model=requested_model,
            call_duration_ms=round((time.perf_counter() - started) * 1000),
        )
        if interview_id:
            event = AiUsageEvent.objects.get(user=request.user, workspace=ws, provider='openai', request_id=exchange.session_id)
            event.metadata = {**event.metadata, 'interview_session_id': str(interview_id), 'interview_mode': 'responses_delegation'}
            event.save(update_fields=['metadata'])
    else:
        record_usage_event(user=request.user, workspace=ws, provider="openai", service="realtime", model=exchange.model or requested_model,
                           requested_model=requested_model, request_id=f"live-unidentified-{uuid.uuid4()}", decision_key="live.session",
                           status="usage_unconfirmed", metadata={"session_id_missing": True}, call_duration_ms=round((time.perf_counter() - started) * 1000))
    return Response({"sdp": exchange.sdp, "session_id": exchange.session_id or None})


@api_view(["POST"])
@permission_classes(GRAPH_PERMS)
def coach_realtime_delegate_view(request):
    ws = _workspace(request.user)
    ser = RealtimeDelegateSerializer(data=request.data)
    ser.is_valid(raise_exception=True)
    data = ser.validated_data
    live_event = AiUsageEvent.objects.filter(provider="openai", request_id=data["session_id"], user=request.user, workspace=ws, service="realtime", status__in=["active", "usage_unconfirmed"]).first()
    if not live_event or live_event.metadata.get("server_ended"):
        return Response({"detail": "نشست زنده پیدا نشد."}, status=404)
    if live_event.metadata.get('interview_session_id'):
        # Interview sessions use Responses delegation; tool calls go to /api/interviews/<id>/tool/.
        return Response({'detail': 'این گفتگوی زنده مخصوص مصاحبه است.', 'code': 'revision_conflict'}, status=409)
    if data.get('interview_session_id'):
        return Response({'detail': 'این گفتگوی زنده به مصاحبه متصل نیست.', 'code': 'revision_conflict'}, status=409)
    key = request_fingerprint([data["session_id"], data["delegation_id"]])
    with transaction.atomic():
        fingerprint, replay = replay_or_lock(ws, "live.delegate", key, data)
        if replay:
            return replay
        live_event = AiUsageEvent.objects.select_for_update().get(pk=live_event.pk, workspace=ws, user=request.user)
        if live_event.metadata.get("server_ended"):
            return Response({"detail": "نشست زنده پایان یافته است.", "code": "live_session_ended"}, status=409)
        if pending_draft(ws):
            return remember_response(ws, "live.delegate", key, fingerprint, Response({"bubbles": [{"role": "assistant", "text": "ابتدا پیش‌نویس را بررسی کنید."}], "draft": None}))
        receipt = IdempotencyRecord.objects.create(workspace=ws, operation="live.delegate", key=key, request_hash=fingerprint, response_payload={"session_id": data["session_id"]})
    asked_at = timezone.now()
    try:
        route, reply, result = classify_live_delegation(data["text"], data["history"], workspace=ws, session_id=data["session_id"])
    except AttachLLMError as exc:
        unavailable = exc.ai_unavailable or hit_since(asked_at)
        response = Response(ai_unavailable_payload() if unavailable else {"detail": "پردازش درخواست ممکن نشد؛ لطفاً دوباره تلاش کنید."}, status=503)
        IdempotencyRecord.objects.filter(pk=receipt.pk, workspace=ws).update(response_payload=response.data, response_status=503, completed_at=timezone.now())
        return response
    if not getattr(result, "ledger_recorded", False):
        record_usage_event(user=request.user, workspace=ws, provider="openai", service="responses", model=result.model, request_id=result.request_id, decision_key="live.delegate", correlation_id=data["session_id"], usage=result.usage)
    with transaction.atomic():
        Workspace.objects.select_for_update().get(pk=ws.pk)
        live_event = AiUsageEvent.objects.select_for_update().get(pk=live_event.pk, workspace=ws, user=request.user)
        if live_event.metadata.get("server_ended"):
            response = Response({"detail": "نشست زنده پایان یافته است."}, status=409)
        elif pending_draft(ws):
            response = Response({"bubbles": [{"role": "assistant", "text": "ابتدا پیش‌نویس را بررسی کنید."}], "draft": None})
        else:
            def make_draft(workspace, kind, payload, request=None):
                return _make_draft(workspace, kind, {**payload, **getattr(result, "decision_metadata", {})}, request=request)
            if route != "talk" and not any(word in data["text"] for word in ("صدا", "تفکر")):
                # Selected delegation: show the model's route and let the user confirm or switch it
                # before any backend action runs (see coach_realtime_delegate_confirm_view).
                IdempotencyRecord.objects.update_or_create(
                    workspace=ws, operation="live.route", key=key,
                    defaults={"request_hash": _text_sha256(data["text"]), "response_status": 200, "completed_at": timezone.now(),
                              "response_payload": {"session_id": data["session_id"], "route": route,
                                                   "decision_metadata": getattr(result, "decision_metadata", {})}},
                )
                payload = {
                    "bubbles": [{"role": "assistant", "text": reply or "این را چطور انجام دهم؟"}],
                    "draft": None,
                    "route_selection": {"delegation_id": data["delegation_id"], "selected": route, "routes": route_choices(), "reply": reply or ""},
                }
            else:
                payload = {"bubbles": [{"role": "assistant", "text": reply or "لطفاً درخواستتان را روشن‌تر بگویید."}], "draft": None}
            response = Response(payload)
        IdempotencyRecord.objects.filter(pk=receipt.pk, workspace=ws).update(response_payload=response.data, response_status=response.status_code, completed_at=timezone.now())
        return response


def _text_sha256(text):
    return hashlib.sha256((text or "").strip().encode("utf-8")).hexdigest()


@api_view(["POST"])
@permission_classes(GRAPH_PERMS)
def coach_realtime_delegate_confirm_view(request):
    """Run the live route the user confirmed (or switched to) on screen. Writes still go through a cream Draft."""
    ws = _workspace(request.user)
    ser = RealtimeRouteConfirmSerializer(data=request.data)
    ser.is_valid(raise_exception=True)
    data = ser.validated_data
    live_event = AiUsageEvent.objects.filter(provider="openai", request_id=data["session_id"], user=request.user, workspace=ws, service="realtime", status__in=["active", "usage_unconfirmed"]).first()
    if not live_event or live_event.metadata.get("server_ended"):
        return Response({"detail": "نشست زنده پیدا نشد.", "code": "live_session_ended"}, status=404)
    if live_event.metadata.get("interview_session_id"):
        return Response({"detail": "این گفتگوی زنده به مصاحبه متصل است.", "code": "revision_conflict"}, status=409)
    key = request_fingerprint([data["session_id"], data["delegation_id"]])
    proposal = IdempotencyRecord.objects.filter(workspace=ws, operation="live.route", key=key).first()
    if proposal is None or proposal.request_hash != _text_sha256(data["text"]) or (proposal.response_payload or {}).get("session_id") != data["session_id"]:
        return Response({"detail": "این انتخاب با درخواست قبلی هماهنگ نیست.", "code": "route_mismatch"}, status=409)
    with transaction.atomic():
        fingerprint, replay = replay_or_lock(ws, "live.delegate.confirm", key, data)
        if replay:
            return replay
        live_event = AiUsageEvent.objects.select_for_update().get(pk=live_event.pk, workspace=ws, user=request.user)
        if live_event.metadata.get("server_ended"):
            return Response({"detail": "نشست زنده پایان یافته است.", "code": "live_session_ended"}, status=409)
        if pending_draft(ws):
            return Response({"bubbles": [{"role": "assistant", "text": "ابتدا پیش‌نویس را بررسی کنید."}], "draft": None})
        receipt = IdempotencyRecord.objects.create(workspace=ws, operation="live.delegate.confirm", key=key, request_hash=fingerprint, response_payload={"session_id": data["session_id"]})
        metadata = (proposal.response_payload or {}).get("decision_metadata") or {}
        if data["route"] != (proposal.response_payload or {}).get("route"):
            metadata = {**metadata, "user_override_route": data["route"]}

        def make_draft(workspace, kind, payload, request=None):
            return _make_draft(workspace, kind, {**payload, **metadata}, request=request)

        if data["route"] == "talk":
            payload = {"bubbles": [{"role": "assistant", "text": "باشه، چیزی تغییر نکرد. ادامه بدهیم."}], "draft": None}
        else:
            payload = handle_say(ws, text=data["text"], chip=route_chip(data["route"]), make_draft=make_draft)
        response = Response(payload)
        IdempotencyRecord.objects.filter(pk=receipt.pk, workspace=ws).update(response_payload=response.data, response_status=response.status_code, completed_at=timezone.now())
        return response


@api_view(["POST"])
@permission_classes(GRAPH_PERMS)
def coach_realtime_end_view(request):
    """Finalize a live session from the server-side clock and return its receipt."""
    ws = _workspace(request.user)
    ser = RealtimeSessionEndSerializer(data=request.data)
    ser.is_valid(raise_exception=True)
    session_id = ser.validated_data["session_id"]
    if not AiUsageEvent.objects.filter(
        provider="openai", request_id=session_id, user=request.user, workspace=ws
    ).exists():
        return Response({"detail": "نشست زنده پیدا نشد."}, status=status.HTTP_404_NOT_FOUND)
    try:
        with transaction.atomic():
            Workspace.objects.select_for_update().get(pk=ws.pk)
            event = finish_realtime_usage(session_id, terminal_usage=ser.validated_data.get("terminal_usage"))
            IdempotencyRecord.objects.filter(workspace=ws, operation__in=["live.delegate", "live.delegate.confirm"], completed_at__isnull=True,
                                            response_payload__session_id=session_id).update(
                completed_at=timezone.now(), response_status=409,
                response_payload={"detail": "نشست قبلی پایان یافته است؛ درخواست معلق اجرا نمی‌شود.", "code": "live_session_ended"})
    except AiUsageEvent.DoesNotExist:
        return Response({"detail": "نشست زنده پیدا نشد."}, status=status.HTTP_404_NOT_FOUND)
    return Response(
        {
            "ok": True,
            "session_id": event.request_id,
            "status": event.status,
            "duration_seconds": float(event.duration_seconds),
            "cost_microusd": event.cost_microusd,
            "usage_source": event.usage_source,
        }
    )


@api_view(["POST"])
@permission_classes(GRAPH_PERMS)
def coach_tool_view(request):
    """Realtime function calls: read_mine / read_kr / prefs / propose_* . Never auto-writes the graph."""
    ws = _workspace(request.user)
    ser = CoachToolSerializer(data=request.data)
    ser.is_valid(raise_exception=True)
    args = ser.validated_data.get("arguments") or {}
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except json.JSONDecodeError:
            args = {"text": args}
    try:
        result = execute_coach_tool(
            ws, ser.validated_data["name"], args, make_draft=_make_draft
        )
    except ValueError as e:
        return Response({"ok": False, "detail": str(e)}, status=400)
    return Response(result)


@api_view(["GET", "PUT", "PATCH"])
@permission_classes(GRAPH_PERMS)
def coach_prefs_view(request):
    ws = _workspace(request.user)
    if request.method == "GET":
        return Response(session_payload(ws).get("prefs"))
    ser = PrefsSerializer(data=request.data)
    ser.is_valid(raise_exception=True)
    saved = {}
    try:
        if "realtime_voice" in ser.validated_data:
            set_pref(ws, "realtime_voice", ser.validated_data["realtime_voice"])
            saved["realtime_voice"] = ser.validated_data["realtime_voice"]
        if "realtime_thinking" in ser.validated_data:
            set_pref(ws, "realtime_thinking", ser.validated_data["realtime_thinking"])
            saved["realtime_thinking"] = ser.validated_data["realtime_thinking"]
        if "assistant_model" in ser.validated_data:
            set_pref(ws, "assistant_model", ser.validated_data["assistant_model"])
            saved["assistant_model"] = ser.validated_data["assistant_model"]
    except ValueError as e:
        return Response({"detail": str(e)}, status=400)
    return Response({"ok": True, **session_payload(ws)["prefs"], **saved})


def _memory_public(m: Memory) -> dict:
    return {
        "id": str(m.id),
        "content": m.content,
        "memory_class": m.memory_class,
        "status": m.status,
        "source": m.source,
    }


@api_view(["GET", "POST"])
@permission_classes(GRAPH_PERMS)
def coach_memory_view(request):
    ws = _workspace(request.user)
    if request.method == "POST":
        ser = MemoryWriteSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        try:
            row = create_stated_memory(ws, ser.validated_data["content"])
        except ValueError as e:
            return Response({"detail": str(e)}, status=400)
        return Response(_memory_public(row), status=status.HTTP_201_CREATED)
    rows = Memory.objects.filter(workspace=ws).exclude(status=Memory.STATUS_ARCHIVED)
    return Response({"memories": [_memory_public(m) for m in rows]})


@api_view(["DELETE"])
@permission_classes(GRAPH_PERMS)
def coach_memory_item_view(request, pk):
    ws = _workspace(request.user)
    row = archive_memory(ws, pk)
    if not row:
        return Response({"detail": "یافت نشد."}, status=404)
    return Response({"ok": True, "id": str(row.id)})


@api_view(["POST"])
@permission_classes(GRAPH_PERMS)
def propose_attach_view(request):
    """AI proposes the missing OKR layers. Never writes until cream apply."""
    ws = _workspace(request.user)
    if not getattr(settings, "OPENAI_API_KEY", ""):
        return Response(
            {"detail": "پیشنهاد لایه روی سرور تنظیم نشده."},
            status=status.HTTP_503_SERVICE_UNAVAILABLE,
        )
    ser = ProposeAttachSerializer(data=request.data)
    ser.is_valid(raise_exception=True)
    child = get_object_or_404(WorkItem, pk=ser.validated_data["child_id"], workspace=ws)
    parent = get_object_or_404(WorkItem, pk=ser.validated_data["parent_id"], workspace=ws)
    if child.pk == parent.pk or child.would_cycle(parent):
        return Response({"detail": "این والد یک حلقه در درخت می‌سازد."}, status=400)
    previous = None
    prev_id = ser.validated_data.get("previous_draft_id")
    if prev_id:
        previous = Draft.objects.filter(
            pk=prev_id, workspace=ws, kind=Draft.KIND_ATTACH
        ).first()
        if previous is None:
            return Response({"detail": "پیشنهاد قبلی پیدا نشد."}, status=404)
    if getattr(settings, "ASYNC_PROPOSALS_ENABLED", False) and is_feature_enabled(ws, "durable_proposals"):
        key = ser.validated_data.get("idempotency_key") or ""
        if not key:
            return Response(
                {"detail": "برای ثبت درخواست شناسهٔ یکتا لازم است.", "code": "idempotency_key_required"},
                status=400,
            )
        from jobs.services import create_attach_job

        request._async_ai_usage_reserved = True
        request._request._async_ai_usage_reserved = True
        return create_attach_job(
            workspace=ws,
            user=request.user,
            child=child,
            parent=parent,
            previous_draft=previous,
            idempotency_key=key,
        )
    asked_at = timezone.now()
    try:
        source_revisions = {str(row["id"]): row["updated_at"].isoformat() for row in ws.items.values("id", "updated_at")}
        payload = propose_attach(ws, child=child, parent=parent, previous=previous)
    except AttachError as exc:
        if hit_since(asked_at):
            return Response(ai_unavailable_payload(), status=503)
        if exc.status == 503:
            return Response({"detail": "پیشنهاد لایه روی سرور تنظیم نشده."}, status=503)
        code = exc.status if exc.status in {400, 502} else 400
        return Response({"detail": exc.detail}, status=code)
    # The decision pipeline turns a provider refusal into a held proposal; say why instead.
    if hit_since(asked_at):
        return Response(ai_unavailable_payload(), status=503)
    provider_usage = payload.pop("_provider_usage", {}) if isinstance(payload, dict) else {}
    if provider_usage:
        record_usage_event(
            user=request.user,
            workspace=ws,
            provider="openai",
            service="llm",
            model=provider_usage.get("model") or payload.get("model") or settings.OPENAI_LLM_MODEL_EASY,
            requested_model=payload.get("model") or "",
            request_id=provider_usage.get("request_id", ""),
            decision_key="hierarchy_attach",
            correlation_id=getattr(request, "request_id", "") or "",
            usage=provider_usage,
        )
    with transaction.atomic():
        Workspace.objects.select_for_update().get(pk=ws.pk)
        current_revisions = {str(row["id"]): row["updated_at"].isoformat() for row in ws.items.select_for_update().values("id", "updated_at")}
        if current_revisions != source_revisions:
            return Response({"detail": "ساختار هنگام پیشنهاد تغییر کرد؛ دوباره تلاش کنید.", "code": "stale_revision"}, status=409)
        draft = _make_draft(ws, Draft.KIND_ATTACH, payload, request=request)
        draft.source_revisions = source_revisions
        draft.source = "hierarchy"
        draft.save(update_fields=["source_revisions", "source"])
    public = {
        "action": payload["action"],
        "child_id": payload["child_id"],
        "parent_id": payload["parent_id"],
        "reject_count": payload["reject_count"],
        "model": payload["model"],
        "reasoning_effort": payload["reasoning_effort"],
        "ops": payload["ops"],
        "reasoning": payload["reasoning"],
    }
    return Response(
        {
            "draft_id": str(draft.id),
            "kind": Draft.KIND_ATTACH,
            "proposal": public,
            "expires_at": draft.expires_at.isoformat(),
            "needs_confirm": True,
            "decision": decision_summary(draft),
        }
    )


@api_view(["POST"])
@permission_classes(GRAPH_PERMS)
def goal_breakdown_view(request, item_id):
    """Propose one legal child layer for an opened objective, KR, or initiative."""
    ws = _workspace(request.user)
    if not is_feature_enabled(ws, "task_decomposition"):
        return Response({"detail": "این قابلیت فعلاً فعال نیست.", "code": "feature_disabled"}, status=404)
    key = str((request.data or {}).get("idempotency_key") or "")[:64]
    try:
        receipt = create_goal_breakdown_draft(workspace=ws, parent_id=item_id, idempotency_key=key)
    except GoalBreakdownError as exc:
        return Response({"detail": exc.detail, "code": "goal_breakdown_unavailable"}, status=exc.status)
    return Response(receipt, status=status.HTTP_200_OK)


@api_view(["POST"])
@permission_classes(GRAPH_PERMS)
@transaction.atomic
def reject_draft_view(request, pk):
    """Expire a HOLD draft without writing. Next open will not re-show it."""
    ws = _workspace(request.user)
    ws = Workspace.objects.select_for_update().get(pk=ws.pk)
    draft = get_object_or_404(Draft.objects.select_for_update(), pk=pk, workspace=ws)
    if draft.applied_at:
        return Response({"ok": True, "already_applied": True})
    if draft.kind == Draft.KIND_DECOMPOSITION:
        return Response(
            {
                "detail": "این پیشنهاد فقط از مسیر اختصاصی خرد کردن کار رد می‌شود.",
                "code": "decomposition_reject_required",
            },
            status=409,
        )
    if draft.kind == Draft.KIND_GOAL_SUGGESTION:
        task_id = str(draft.payload.get("child_id") or "")
        task = WorkItem.objects.select_for_update().filter(pk=task_id, workspace=ws).first()
        if task:
            WorkItem.objects.filter(pk=task.pk).update(goal_suggestion_revision=task.updated_at.isoformat())
    draft.expires_at = timezone.now()
    draft.save(update_fields=["expires_at"])
    record_draft_outcome(draft, action="reject")
    record_product_event(
        ws,
        "proposal_rejected",
        event_key=f"proposal_rejected:{draft.pk}",
        entity_type="draft",
        entity_id=draft.pk,
        properties={"source": _draft_analytics_source(draft.kind)},
        request=request,
    )
    return Response({"ok": True, "rejected": True})


@api_view(["GET", "POST"])
@permission_classes(GRAPH_PERMS)
def goal_suggestion_view(request, pk):
    ws = _workspace(request.user)
    task = get_object_or_404(WorkItem, pk=pk, workspace=ws)
    if not is_feature_enabled(ws, "goal_suggestions"):
        return Response({"status": "none", "child_id": str(task.pk)})
    if request.method == "GET":
        draft = Draft.objects.filter(workspace=ws, kind=Draft.KIND_GOAL_SUGGESTION, payload__child_id=str(task.pk), applied_at__isnull=True, expires_at__gt=timezone.now()).order_by("-created_at").first()
        return Response(public_suggestion(draft) if draft else {"status": "none", "child_id": str(task.pk)})
    return Response(request_goal_suggestion(workspace=ws, task=task, source="item"))


@api_view(["GET"])
@permission_classes(GRAPH_PERMS)
def trash_view(request):
    return Response({"batches": trash.trash_batches(_workspace(request.user)), "keep_days": trash.TRASH_DAYS})


@api_view(["POST"])
@permission_classes(GRAPH_PERMS)
def trash_restore_view(request, batch_id):
    result = trash.restore_batch(_workspace(request.user), batch_id)
    if not result["restored"]:
        return Response({"detail": "این مورد در سطل زباله نیست.", "code": "not_in_trash"}, status=status.HTTP_404_NOT_FOUND)
    return Response(result)
