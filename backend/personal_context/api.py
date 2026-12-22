import re
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import F
from django.db.models import Q
from django.utils import timezone
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.permissions import CanUsePlanner
from graph.models import WorkItem, WorkItemContext
from jobs.models import ProposalJob

from .models import ContextFact, PersonalContext, PersonalProfile, TaskPattern
from .serializers import ContextFactSerializer, PersonalContextSerializer, TaskPatternSerializer


def _workspace(user):
    from graph.tenant import resolve_request_workspace

    return resolve_request_workspace(user, ensure_default_pack=False)


def _profile(workspace):
    profile, _ = PersonalProfile.objects.get_or_create(workspace=workspace)
    return profile


def _feature_payload(workspace):
    return {
        "interview": bool(getattr(settings, "PERSONAL_INTERVIEW_ENABLED", False)),
        "autofill": bool(getattr(settings, "PERSONAL_CONTEXT_AUTOFILL_ENABLED", False)),
        "automation_mode": workspace.personal_automation_mode,
    }


def _interview_done(workspace):
    from interviews.live import interview_done

    return interview_done(workspace)


def _is_interview_due(profile):
    return profile.last_reviewed_at is None or profile.last_reviewed_at <= timezone.now() - timedelta(days=30)


def _exception_interview_due(workspace):
    """Return true after two independent, similar no-match captures in 14 days."""
    cutoff = timezone.now() - timedelta(days=int(getattr(settings, "PERSONAL_CONTEXT_OUTLIER_DAYS", 14)))
    jobs = ProposalJob.objects.filter(
        workspace=workspace,
        kind=ProposalJob.KIND_PERSONAL_AUTOFILL,
        status=ProposalJob.STATUS_SUCCEEDED,
        created_at__gte=cutoff,
        result_data__status="no_match",
    ).order_by("created_at")
    rows = []
    for job in jobs:
        if not job.child_id:
            continue
        title = WorkItem.objects.filter(pk=job.child_id, workspace=workspace).values_list("title", flat=True).first() or ""
        tokens = {token for token in re.findall(r"[\w\u0600-\u06ff]+", title.casefold()) if len(token) > 1}
        if tokens:
            rows.append((str(job.child_id), tokens))
    for index, (item_id, tokens) in enumerate(rows):
        for other_id, other_tokens in rows[index + 1:]:
            if item_id == other_id:
                continue
            union = tokens | other_tokens
            if union and len(tokens & other_tokens) / len(union) >= 0.4:
                return True
    return False


def _profile_revision_conflict(profile, expected):
    return expected is None or expected != profile.revision


def _conflict_response(profile, *, context=None):
    payload = {"code": "revision_conflict", "error": "revision_conflict", "revision": profile.revision}
    if context is not None:
        payload["context_revision"] = context.revision
    return Response(payload, status=409)


def _validate_json_string_list(value, field, *, max_items=32, max_length=240):
    if not isinstance(value, list) or len(value) > max_items:
        return f"{field} must be a list of at most {max_items} strings."
    if any(not isinstance(item, str) or len(item) > max_length for item in value):
        return f"{field} contains an invalid string."
    return None


def _busy_only_cleanup(context):
    """Remove descriptive work-profile details while preserving busy windows elsewhere."""
    context.definition = ""
    context.included_examples = []
    context.excluded_examples = []
    context.planning_mode = ""
    context.save(update_fields=["definition", "included_examples", "excluded_examples", "planning_mode"])
    TaskPattern.objects.filter(context=context).update(
        revision=F("revision") + 1,
        status=TaskPattern.STATUS_ARCHIVED,
        definition="",
        positive_examples=[],
        negative_examples=[],
        defaults={},
        evidence_refs=[],
    )
    ContextFact.objects.filter(workspace=context.workspace, subject_id=str(context.pk)).delete()
    WorkItem.objects.filter(workspace=context.workspace, primary_context=context).update(
        primary_context=None, revision=F("revision") + 1, updated_at=timezone.now()
    )
    WorkItem.objects.filter(workspace=context.workspace, context_links__context=context).exclude(
        primary_context=context
    ).distinct().update(revision=F("revision") + 1, updated_at=timezone.now())
    WorkItemContext.objects.filter(workspace=context.workspace, context=context).delete()


def _visible_context(context):
    data = PersonalContextSerializer(context).data
    if context.scope_mode == PersonalContext.SCOPE_BUSY_ONLY:
        data.update({
            "aliases": [],
            "definition": "",
            "included_examples": [],
            "excluded_examples": [],
            "planning_mode": "",
        })
    return data


def _record_user_facts(context, fields):
    now = timezone.now()
    permitted = {
        "kind", "label", "aliases", "definition", "included_examples", "excluded_examples",
        "parent_context", "planning_mode", "scope_mode", "weekly_capacity_minutes",
    }
    if context.scope_mode == PersonalContext.SCOPE_BUSY_ONLY:
        ContextFact.objects.filter(workspace=context.workspace, subject_id=str(context.pk)).delete()
        return
    for field, raw_value in fields.items():
        if field not in permitted:
            continue
        ContextFact.objects.filter(
            workspace=context.workspace,
            subject_id=str(context.pk),
            field_key=f"context.{field}",
            status=ContextFact.STATUS_CONFIRMED,
        ).update(status=ContextFact.STATUS_SUPERSEDED, revision=F("revision") + 1, updated_at=now)
        value = raw_value.pk if hasattr(raw_value, "pk") else raw_value
        if hasattr(value, "hex"):
            value = str(value)
        ContextFact.objects.create(
            workspace=context.workspace,
            subject_id=str(context.pk),
            field_key=f"context.{field}",
            typed_value={"value": value},
            source_kind=ContextFact.SOURCE_EXPLICIT,
            source_ref=f"manual-context-edit:{context.pk}",
            source_revision=context.revision,
            status=ContextFact.STATUS_CONFIRMED,
            confirmed_at=now,
        )


class PersonalContextCollectionView(APIView):
    permission_classes = [IsAuthenticated, CanUsePlanner]

    def get(self, request):
        workspace = _workspace(request.user)
        profile = _profile(workspace)
        contexts = PersonalContext.objects.filter(workspace=workspace).order_by("created_at", "id")
        busy_context_ids = list(contexts.filter(scope_mode=PersonalContext.SCOPE_BUSY_ONLY).values_list("pk", flat=True))
        patterns = TaskPattern.objects.filter(
            workspace=workspace, status=TaskPattern.STATUS_CONFIRMED
        ).filter(Q(context__isnull=True) | ~Q(context__scope_mode=PersonalContext.SCOPE_BUSY_ONLY)).order_by("created_at", "id")
        facts = ContextFact.objects.filter(
            workspace=workspace, status=ContextFact.STATUS_CONFIRMED
        ).exclude(subject_id__in=[str(pk) for pk in busy_context_ids]).order_by("created_at", "id")
        return Response({
            **{
                "revision": profile.revision,
                "policy_version": profile.policy_version,
                "last_reviewed_at": profile.last_reviewed_at,
            },
            "contexts": [_visible_context(context) for context in contexts],
            "patterns": TaskPatternSerializer(patterns, many=True).data,
            "facts": ContextFactSerializer(facts, many=True).data,
            "interview_due": _is_interview_due(profile),
            "interview_done": _interview_done(workspace),
            "exception_interview_due": _exception_interview_due(workspace),
            "features": _feature_payload(workspace),
        })

    def post(self, request):
        workspace = _workspace(request.user)
        data = request.data
        expected = data.get("expected_revision")
        fields = data.get("context", {key: value for key, value in data.items() if key != "expected_revision"})
        serializer = PersonalContextSerializer(data=fields, context={"workspace": workspace})
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)
        with transaction.atomic():
            profile = PersonalProfile.objects.select_for_update().get_or_create(workspace=workspace)[0]
            if _profile_revision_conflict(profile, expected):
                return _conflict_response(profile)
            context = serializer.save(workspace=workspace)
            if context.scope_mode == PersonalContext.SCOPE_BUSY_ONLY:
                _busy_only_cleanup(context)
            _record_user_facts(context, serializer.validated_data)
            PersonalProfile.objects.filter(pk=profile.pk).update(revision=F("revision") + 1)
            profile.refresh_from_db()
        return Response({"context": _visible_context(context), "revision": profile.revision}, status=201)


class PersonalContextDetailView(APIView):
    permission_classes = [IsAuthenticated, CanUsePlanner]

    def patch(self, request, pk):
        workspace = _workspace(request.user)
        with transaction.atomic():
            profile, _ = PersonalProfile.objects.select_for_update().get_or_create(workspace=workspace)
            expected_profile = request.data.get("expected_revision")
            if _profile_revision_conflict(profile, expected_profile):
                return _conflict_response(profile)
            context = PersonalContext.objects.select_for_update().filter(workspace=workspace, pk=pk).first()
            if context is None:
                return Response({"code": "not_found", "error": "not_found"}, status=404)
            expected_context = request.data.get("expected_context_revision")
            if expected_context != context.revision:
                return _conflict_response(profile, context=context)
            fields = request.data.get("context", {})
            serializer = PersonalContextSerializer(
                context, data=fields, partial=True, context={"workspace": workspace}
            )
            if not serializer.is_valid():
                return Response({"code": "invalid_candidate", "details": serializer.errors}, status=400)
            changed_fields = dict(serializer.validated_data)
            context = serializer.save(revision=context.revision + 1)
            if context.scope_mode == PersonalContext.SCOPE_BUSY_ONLY:
                _busy_only_cleanup(context)
            _record_user_facts(context, changed_fields)
            PersonalProfile.objects.filter(pk=profile.pk).update(revision=F("revision") + 1)
            profile.refresh_from_db()
            context.refresh_from_db()
        return Response({"context": _visible_context(context), "revision": profile.revision})

    def delete(self, request, pk):
        workspace = _workspace(request.user)
        with transaction.atomic():
            profile, _ = PersonalProfile.objects.select_for_update().get_or_create(workspace=workspace)
            expected_profile = request.data.get("expected_revision")
            if _profile_revision_conflict(profile, expected_profile):
                return _conflict_response(profile)
            context = PersonalContext.objects.select_for_update().filter(workspace=workspace, pk=pk).first()
            if context is None:
                return Response({"code": "not_found", "error": "not_found"}, status=404)
            if request.data.get("expected_context_revision") != context.revision:
                return _conflict_response(profile, context=context)
            context.status = PersonalContext.STATUS_ARCHIVED
            context.revision += 1
            context.save(update_fields=["status", "revision"])
            PersonalProfile.objects.filter(pk=profile.pk).update(revision=F("revision") + 1)
            profile.refresh_from_db()
        return Response({"code": "archived", "archived": True, "revision": profile.revision})
