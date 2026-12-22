from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from accounts.permissions import CanUsePlanner
from analytics.events import record_product_event
from analytics.flags import is_feature_enabled
from analytics.models import WorkspaceFeatureFlag
from graph.attach import AttachError, apply_batch
from graph.dates import local_today
from graph.idempotency import IDEMPOTENCY_CONFLICT, remember_response, replay_or_lock
from graph.models import Draft, PackInstall, WorkItem, Workspace
from graph.packs import OKR_PLACEHOLDER_TITLE, install_pack
from graph.serializers import WorkItemSerializer
from planning.models import PrimaryFocusAssignment, StrategicCommitment
from planning.recommendations import choose_must_win
from planning.services import set_primary_focus

from .models import OnboardingSession
from .proposals import sanitize_onboarding_ops
from .serializers import BrainDumpSerializer, FocusSerializer, ManualProposalSerializer, ProposalRequestSerializer

PERMISSIONS = [IsAuthenticated, CanUsePlanner]


def _workspace(user):
    workspace, _created = Workspace.objects.get_or_create(owner=user, defaults={"name": "فضای شخصی"})
    if not workspace.pack_installs.filter(pack=PackInstall.PACK_OKR).exists():
        install_pack(workspace, PackInstall.PACK_OKR)
    return workspace


def _feature_gate(workspace):
    return is_feature_enabled(workspace, "core_onboarding")


def _session(workspace, *, lock=False):
    if lock:
        Workspace.objects.select_for_update().get(pk=workspace.pk)
    session, created = OnboardingSession.objects.get_or_create(workspace=workspace)
    if lock:
        session = OnboardingSession.objects.select_for_update().get(pk=session.pk)
    if not created:
        return session, False
    record_product_event(
        workspace,
        "onboarding_started",
        event_key=f"onboarding_started:{session.pk}",
        entity_type="account",
    )
    return session, True


def _session_data(session):
    from jobs.models import ProposalJob

    proposal = None
    proposal_job = None
    if session.proposal_job_id:
        job = ProposalJob.objects.filter(pk=session.proposal_job_id, workspace=session.workspace).first()
        if job:
            proposal_job = {
                "job_id": str(job.pk),
                "status": job.status,
                "error_code": job.error_code or None,
                "correlation_id": str(job.correlation_id),
            }
    if session.proposal_draft_id:
        draft = session.proposal_draft
        if draft and not draft.is_expired() and not draft.applied_at:
            proposal = {
                "draft_id": str(draft.pk),
                "proposal": draft.payload,
                "expires_at": draft.expires_at.isoformat(),
                "decision": (draft.validation or {}).get("decision"),
            }
    return {
        "id": str(session.pk),
        "status": session.status,
        "step": session.step,
        "focus_objective_id": str(session.focus_objective_id) if session.focus_objective_id else None,
        "brain_dump": session.brain_dump,
        "proposal": proposal,
        "proposal_job": proposal_job,
        "first_must_win_visible_at": session.first_must_win_visible_at.isoformat() if session.first_must_win_visible_at else None,
    }


def _expire_active_draft(session, workspace, *, request=None):
    draft = Draft.objects.select_for_update().filter(
        pk=session.proposal_draft_id, workspace=workspace, applied_at__isnull=True
    ).first() if session.proposal_draft_id else None
    if draft and not draft.is_expired():
        draft.expires_at = timezone.now()
        draft.save(update_fields=["expires_at"])
        record_product_event(
            workspace,
            "proposal_rejected",
            event_key=f"proposal_rejected:{draft.pk}",
            entity_type="draft",
            entity_id=draft.pk,
            properties={"source": "onboarding"},
            request=request,
        )


def _enabled_features(workspace):
    return {
        flag.key: flag.enabled
        for flag in WorkspaceFeatureFlag.objects.filter(
            workspace=workspace, key__in=["today_primary_focus", "weekly_planning"]
        )
    }


@api_view(["GET"])
@permission_classes(PERMISSIONS)
@transaction.atomic
def state_view(request):
    from graph.views import _workspace as graph_workspace

    workspace = graph_workspace(request.user)
    if not _feature_gate(workspace):
        return Response({"enabled": False, "session": None, "objectives": []})
    session, _ = _session(workspace)
    objectives = WorkItem.objects.filter(
        workspace=workspace, okr_level=WorkItem.OKR_OBJECTIVE, status__in=WorkItem.STATUS_ACTIVE
    ).order_by("created_at")
    return Response({
        "enabled": True,
        "session": _session_data(session),
        "objectives": [
            {"id": str(item.pk), "title": item.title, "placeholder": item.title == OKR_PLACEHOLDER_TITLE}
            for item in objectives
        ],
        "planning_features": _enabled_features(workspace),
    })


@api_view(["POST"])
@permission_classes(PERMISSIONS)
@transaction.atomic
def focus_view(request):
    from graph.views import _workspace as graph_workspace

    workspace = graph_workspace(request.user)
    if not _feature_gate(workspace):
        return Response({"detail": "راهنمای شروع فعال نیست.", "code": "feature_not_enabled"}, status=404)
    session, _ = _session(workspace, lock=True)
    if session.status != OnboardingSession.STATUS_IN_PROGRESS:
        return Response({"detail": "راهنمای شروع پایان یافته است.", "code": "onboarding_closed"}, status=409)
    serializer = FocusSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    body = serializer.validated_data
    request_data = {"objective_id": str(body.get("objective_id") or ""), "title": body["title"]}
    key = body["idempotency_key"]
    fingerprint, replay = replay_or_lock(workspace, "onboarding.focus", key, request_data)
    if replay:
        return replay

    if body.get("objective_id"):
        objective = WorkItem.objects.filter(
            pk=body["objective_id"], workspace=workspace, okr_level=WorkItem.OKR_OBJECTIVE
        ).first()
        if objective is None:
            return Response({"detail": "این هدف در دسترس نیست.", "code": "objective_unavailable"}, status=404)
    elif session.focus_objective_id:
        objective = WorkItem.objects.filter(
            pk=session.focus_objective_id, workspace=workspace, okr_level=WorkItem.OKR_OBJECTIVE
        ).first()
        if objective is None:
            return Response({"detail": "هدف آغاز پیدا نشد.", "code": "objective_unavailable"}, status=409)
        if objective.title == OKR_PLACEHOLDER_TITLE:
            serializer = WorkItemSerializer(
                objective, data={"title": body["title"]}, partial=True, context={"workspace": workspace}
            )
            serializer.is_valid(raise_exception=True)
            objective = serializer.save()
        else:
            return Response({"detail": "تمرکز این راه‌اندازی قبلاً ثبت شده است."}, status=409)
    else:
        placeholder = WorkItem.objects.filter(
            workspace=workspace, okr_level=WorkItem.OKR_OBJECTIVE, title=OKR_PLACEHOLDER_TITLE
        ).first()
        if placeholder:
            serializer = WorkItemSerializer(
                placeholder, data={"title": body["title"]}, partial=True, context={"workspace": workspace}
            )
            serializer.is_valid(raise_exception=True)
            objective = serializer.save()
        else:
            serializer = WorkItemSerializer(
                data={"title": body["title"], "okr_level": WorkItem.OKR_OBJECTIVE},
                context={"workspace": workspace},
            )
            serializer.is_valid(raise_exception=True)
            objective = serializer.save()

    current = PrimaryFocusAssignment.objects.filter(workspace=workspace, ended_at__isnull=True).first()
    set_primary_focus(
        workspace,
        request.user,
        objective.pk,
        current.pk if current else None,
        request=request,
        source=PrimaryFocusAssignment.SOURCE_ONBOARDING,
    )
    for flag in ("today_primary_focus", "weekly_planning"):
        WorkspaceFeatureFlag.objects.update_or_create(
            workspace=workspace, key=flag, defaults={"enabled": True}
        )
    session.focus_objective = objective
    session.step = OnboardingSession.STEP_BRAIN_DUMP
    session.save(update_fields=["focus_objective", "step", "updated_at"])
    response = Response({"session": _session_data(session), "objective_id": str(objective.pk)})
    return remember_response(workspace, "onboarding.focus", key, fingerprint, response)


@api_view(["POST"])
@permission_classes(PERMISSIONS)
@transaction.atomic
def brain_dump_view(request):
    from graph.views import _workspace as graph_workspace

    workspace = graph_workspace(request.user)
    if not _feature_gate(workspace):
        return Response({"detail": "راهنمای شروع فعال نیست.", "code": "feature_not_enabled"}, status=404)
    session = get_object_or_404(OnboardingSession.objects.select_for_update(), workspace=workspace)
    if session.status != OnboardingSession.STATUS_IN_PROGRESS or not session.focus_objective_id:
        return Response({"detail": "ابتدا تمرکز اصلی را ثبت کنید.", "code": "focus_required"}, status=409)
    serializer = BrainDumpSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    text = serializer.validated_data["text"]
    key = serializer.validated_data["idempotency_key"]
    fingerprint, replay = replay_or_lock(workspace, "onboarding.brain_dump", key, {"text": text})
    if replay:
        return replay
    if session.brain_dump != text:
        _cancel_pending_proposal(session, workspace)
        _expire_active_draft(session, workspace, request=request)
        session.proposal_draft = None
        session.proposal_job_id = None
    session.brain_dump = text
    session.step = OnboardingSession.STEP_PROPOSAL
    session.save(update_fields=["brain_dump", "step", "updated_at"])
    record_product_event(
        workspace,
        "brain_dump_submitted",
        event_key=f"brain_dump_submitted:{session.pk}",
        entity_type="primary_focus",
        entity_id=session.focus_objective_id,
        properties={"count": len(text.splitlines())},
        request=request,
    )
    response = Response({"session": _session_data(session)})
    return remember_response(workspace, "onboarding.brain_dump", key, fingerprint, response)


@api_view(["POST"])
@permission_classes(PERMISSIONS)
@transaction.atomic
def proposal_view(request):
    from graph.views import _workspace as graph_workspace
    from jobs.services import create_onboarding_job

    workspace = graph_workspace(request.user)
    if not _feature_gate(workspace) or not is_feature_enabled(workspace, "durable_proposals"):
        return Response({"detail": "پیشنهاد خودکار در دسترس نیست.", "code": "ai_unavailable"}, status=503)
    if not getattr(settings, "ASYNC_PROPOSALS_ENABLED", False) or not getattr(settings, "OPENAI_API_KEY", ""):
        return Response({"detail": "پیشنهاد خودکار در دسترس نیست.", "code": "ai_unavailable"}, status=503)
    session = get_object_or_404(OnboardingSession.objects.select_for_update(), workspace=workspace)
    if not session.focus_objective_id or len(session.brain_dump.splitlines()) not in range(3, 6):
        return Response({"detail": "تمرکز و سه تا پنج کار لازم است.", "code": "onboarding_input_required"}, status=409)
    if session.proposal_draft_id:
        current = Draft.objects.filter(pk=session.proposal_draft_id, workspace=workspace).first()
        if current and not current.is_expired() and not current.applied_at:
            return Response({"detail": "یک پیشنهاد برای تأیید باز است.", "code": "proposal_already_pending"}, status=409)
    if session.proposal_job_id:
        from jobs.models import ProposalJob

        current_job = ProposalJob.objects.filter(pk=session.proposal_job_id, workspace=workspace).first()
        if current_job and current_job.status in {
            ProposalJob.STATUS_QUEUED, ProposalJob.STATUS_RUNNING, ProposalJob.STATUS_RETRY_WAIT,
        }:
            return Response({
                "job_id": str(current_job.pk), "status": current_job.status,
                "correlation_id": str(current_job.correlation_id), "poll_after_ms": 1200,
            }, status=202)
    serializer = ProposalRequestSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    return create_onboarding_job(
        workspace=workspace,
        user=request.user,
        session=session,
        idempotency_key=serializer.validated_data["idempotency_key"],
    )


def _revision_snapshot(workspace):
    return {str(row["id"]): row["updated_at"].isoformat() for row in workspace.items.values("id", "updated_at")}


@api_view(["POST"])
@permission_classes(PERMISSIONS)
@transaction.atomic
def manual_proposal_view(request):
    from graph.views import _workspace as graph_workspace

    workspace = graph_workspace(request.user)
    if not _feature_gate(workspace):
        return Response({"detail": "راهنمای شروع فعال نیست.", "code": "feature_not_enabled"}, status=404)
    session = get_object_or_404(OnboardingSession.objects.select_for_update(), workspace=workspace)
    if session.status != OnboardingSession.STATUS_IN_PROGRESS or not session.focus_objective_id or not session.brain_dump:
        return Response({"detail": "ابتدا تمرکز و فهرست کارها را ثبت کنید.", "code": "onboarding_input_required"}, status=409)
    if session.proposal_job_id:
        from jobs.models import ProposalJob

        current_job = ProposalJob.objects.filter(pk=session.proposal_job_id, workspace=workspace).first()
        if current_job and current_job.status in {
            ProposalJob.STATUS_QUEUED, ProposalJob.STATUS_RUNNING, ProposalJob.STATUS_RETRY_WAIT,
        }:
            return Response({"detail": "پیشنهاد خودکار هنوز در حال آماده‌شدن است.", "code": "proposal_in_progress"}, status=409)
    if session.proposal_draft_id:
        current = Draft.objects.filter(pk=session.proposal_draft_id, workspace=workspace).first()
        if current and not current.is_expired() and not current.applied_at:
            return Response({"detail": "یک پیشنهاد برای تأیید باز است.", "code": "proposal_already_pending"}, status=409)
    serializer = ManualProposalSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    body = serializer.validated_data
    key = body["idempotency_key"]
    input_hash, replay = replay_or_lock(
        workspace,
        "onboarding.manual_proposal",
        key,
        {k: v for k, v in body.items() if k != "idempotency_key"},
    )
    if replay:
        return replay
    tasks = session.brain_dump.splitlines()
    ops = [
        {"op": "create", "temp_id": "manual_kr", "okr_level": WorkItem.OKR_KEY_RESULT,
         "title": body["key_result"], "parent_id": str(session.focus_objective_id)},
        {"op": "create", "temp_id": "manual_initiative", "okr_level": WorkItem.OKR_INITIATIVE,
         "title": body["initiative"], "parent_id": "manual_kr"},
    ]
    if body.get("metric_target") is not None:
        ops[0]["metric_target"] = body["metric_target"]
    if body.get("metric_unit"):
        ops[0]["metric_unit"] = body["metric_unit"]
    for index, title in enumerate(tasks, 1):
        ops.append({
            "op": "create", "temp_id": f"manual_task_{index}", "okr_level": WorkItem.OKR_TASK,
            "title": title, "parent_id": "manual_initiative",
        })
    ops = sanitize_onboarding_ops(
        ops,
        workspace=workspace,
        focus_id=str(session.focus_objective_id),
        brain_dump=(session.brain_dump + f"\n{body.get('metric_target')}" if body.get("metric_target") is not None else session.brain_dump),
    )
    payload = {
        "action": "batch",
        "focus_id": str(session.focus_objective_id),
        "ops": ops,
        "reasoning": "ساختار بر پایهٔ چیزهایی است که خودتان نوشتید.",
        "model": "manual",
        "reasoning_effort": "none",
        "reject_count": 0,
    }
    draft = Draft.objects.create(
        workspace=workspace,
        kind=Draft.KIND_ONBOARDING,
        payload=payload,
        expires_at=timezone.now() + timedelta(minutes=getattr(settings, "DRAFT_TTL_MINUTES", 30)),
        schema_version=1,
        source="manual",
        validation={"valid": True, "validator": "sanitize_onboarding_ops"},
        provenance={"provider": "none", "source": "user_input"},
        source_revisions=_revision_snapshot(workspace),
    )
    session.manual_key_result = body["key_result"]
    session.manual_initiative = body["initiative"]
    session.manual_metric_target = body.get("metric_target")
    session.manual_metric_unit = body.get("metric_unit", "")
    session.proposal_draft = draft
    session.proposal_job_id = None
    session.step = OnboardingSession.STEP_PROPOSAL
    session.save(update_fields=["manual_key_result", "manual_initiative", "manual_metric_target", "manual_metric_unit", "proposal_draft", "proposal_job_id", "step", "updated_at"])
    record_product_event(
        workspace,
        "proposal_created",
        event_key=f"proposal_created:{draft.pk}",
        entity_type="draft",
        entity_id=draft.pk,
        properties={"source": "onboarding"},
        request=request,
    )
    response = Response({"draft_id": str(draft.pk), "kind": draft.kind, "proposal": payload, "expires_at": draft.expires_at.isoformat(), "needs_confirm": True}, status=201)
    return remember_response(workspace, "onboarding.manual_proposal", key, input_hash, response)


@api_view(["POST"])
@permission_classes(PERMISSIONS)
@transaction.atomic
def reject_proposal_view(request):
    from graph.views import _workspace as graph_workspace

    workspace = graph_workspace(request.user)
    workspace = Workspace.objects.select_for_update().get(pk=workspace.pk)
    session = get_object_or_404(OnboardingSession.objects.select_for_update(), workspace=workspace)
    _cancel_pending_proposal(session, workspace)
    if session.proposal_draft_id:
        draft = Draft.objects.filter(pk=session.proposal_draft_id, workspace=workspace).first()
        if draft and not draft.applied_at:
            draft.expires_at = timezone.now()
            draft.save(update_fields=["expires_at"])
            from semantic_judgments.learning import record_draft_outcome
            record_draft_outcome(draft, action="reject")
            record_product_event(
                workspace,
                "proposal_rejected",
                event_key=f"proposal_rejected:{draft.pk}",
                entity_type="draft",
                entity_id=draft.pk,
                properties={"source": "onboarding"},
                request=request,
            )
    session.proposal_draft = None
    session.proposal_job_id = None
    session.step = OnboardingSession.STEP_BRAIN_DUMP
    session.save(update_fields=["proposal_draft", "proposal_job_id", "step", "updated_at"])
    return Response({"session": _session_data(session)})


def _cancel_pending_proposal(session, workspace):
    """Make a queued or in-flight proposal unable to publish a Draft after rejection."""
    from jobs.models import OutboxEvent, ProposalJob

    if not session.proposal_job_id:
        return
    job = ProposalJob.objects.select_for_update().filter(
        pk=session.proposal_job_id, workspace=workspace
    ).first()
    if job and job.status in {
        ProposalJob.STATUS_QUEUED,
        ProposalJob.STATUS_RUNNING,
        ProposalJob.STATUS_RETRY_WAIT,
    }:
        job.status = ProposalJob.STATUS_FAILED
        job.error_code = "proposal_rejected"
        job.input_data = {}
        job.completed_at = timezone.now()
        job.lease_expires_at = None
        job.save(update_fields=["status", "error_code", "input_data", "completed_at", "lease_expires_at", "updated_at"])
        OutboxEvent.objects.filter(
            workspace=workspace, aggregate_id=job.pk, status=OutboxEvent.STATUS_PENDING
        ).update(status=OutboxEvent.STATUS_CONSUMED, last_error_code="proposal_rejected")


@api_view(["POST"])
@permission_classes(PERMISSIONS)
@transaction.atomic
def first_must_win_visible_view(request):
    from graph.views import _workspace as graph_workspace

    workspace = graph_workspace(request.user)
    session = get_object_or_404(OnboardingSession.objects.select_for_update(), workspace=workspace)
    if session.status != OnboardingSession.STATUS_IN_PROGRESS or not session.focus_objective_id:
        return Response({"detail": "راهنمای شروع فعال نیست.", "code": "onboarding_closed"}, status=409)
    selected = choose_must_win(workspace, local_today()).get("task")
    if selected is None or selected.parent is None or selected.parent.parent is None or selected.parent.parent.parent_id != session.focus_objective_id:
        return Response({"detail": "هنوز Must Win آماده نیست.", "code": "must_win_unavailable"}, status=409)
    if session.first_must_win_visible_at is None:
        session.first_must_win_visible_at = timezone.now()
        session.step = OnboardingSession.STEP_COMMITMENT
        session.save(update_fields=["first_must_win_visible_at", "step", "updated_at"])
        record_product_event(
            workspace,
            "first_must_win_visible",
            event_key=f"first_must_win_visible:{session.pk}",
            entity_type="primary_focus",
            entity_id=session.focus_objective_id,
            request=request,
        )
    return Response({"visible": True, "task_id": str(selected.pk), "visible_at": session.first_must_win_visible_at.isoformat()})


@api_view(["POST"])
@permission_classes(PERMISSIONS)
@transaction.atomic
def complete_view(request):
    from graph.views import _workspace as graph_workspace

    workspace = graph_workspace(request.user)
    session = get_object_or_404(OnboardingSession.objects.select_for_update(), workspace=workspace)
    if session.status != OnboardingSession.STATUS_IN_PROGRESS or not session.first_must_win_visible_at:
        return Response({"detail": "ابتدا Must Win را ببینید.", "code": "must_win_not_seen"}, status=409)
    commitment = StrategicCommitment.objects.filter(
        workspace=workspace,
        date=local_today(),
        status__in=[StrategicCommitment.STATUS_PLANNED, StrategicCommitment.STATUS_ACTIVE],
    ).select_related("task__parent__parent").first()
    if (
        commitment is None
        or commitment.task.parent is None
        or commitment.task.parent.parent is None
        or commitment.task.parent.parent.parent_id != session.focus_objective_id
    ):
        return Response({"detail": "ابتدا Must Win امروز را شروع کنید.", "code": "must_win_not_committed"}, status=409)
    session.status = OnboardingSession.STATUS_COMPLETED
    session.step = OnboardingSession.STEP_TODAY
    session.completed_at = timezone.now()
    session.brain_dump = ""
    session.manual_key_result = ""
    session.manual_initiative = ""
    session.manual_metric_target = None
    session.manual_metric_unit = ""
    session.save(update_fields=["status", "step", "completed_at", "brain_dump", "manual_key_result", "manual_initiative", "manual_metric_target", "manual_metric_unit", "updated_at"])
    return Response({"session": _session_data(session), "completed": True})


@api_view(["POST"])
@permission_classes(PERMISSIONS)
@transaction.atomic
def skip_view(request):
    from graph.views import _workspace as graph_workspace

    workspace = graph_workspace(request.user)
    session = get_object_or_404(OnboardingSession.objects.select_for_update(), workspace=workspace)
    if session.status == OnboardingSession.STATUS_IN_PROGRESS:
        _cancel_pending_proposal(session, workspace)
        _expire_active_draft(session, workspace)
        session.status = OnboardingSession.STATUS_SKIPPED
        session.brain_dump = ""
        session.proposal_job_id = None
        session.proposal_draft = None
        session.save(update_fields=["status", "brain_dump", "proposal_job_id", "proposal_draft", "updated_at"])
    return Response({"session": _session_data(session), "skipped": True})
