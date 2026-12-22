from django.db import transaction
from rest_framework import serializers, status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from ai.quota import AI_UNAVAILABLE_CODE, ai_unavailable_payload
from accounts.permissions import CanUsePlanner
from graph.tenant import resolve_request_workspace

from . import history
from .models import InterviewSession
from .services import (
    InterviewError,
    cancel_interview,
    configure_modules,
    confirm_summary,
    get_current_session,
    pause_interview,
    public_session,
    resume_interview,
    select_sources,
    start_interview,
    submit_interview_answer,
    available_sources,
)


class _BaseInterviewView(APIView):
    permission_classes = [IsAuthenticated, CanUsePlanner]

    def handle_error(self, error):
        if error.code == AI_UNAVAILABLE_CODE:
            return Response({"error": error.code, **ai_unavailable_payload()}, status=503)
        return Response({"error": error.code}, status=error.status)

    def get_session(self, request, session_id):
        workspace = resolve_request_workspace(request.user, create=False)
        if workspace is None:
            return None
        return InterviewSession.objects.filter(pk=session_id, workspace=workspace).first()


class StartInterviewSerializer(serializers.Serializer):
    trigger = serializers.ChoiceField(choices=InterviewSession.TRIGGER_CHOICES, default=InterviewSession.TRIGGER_SETUP)
    mode = serializers.ChoiceField(choices=["auto", "assistant", "interview"], required=False, default="auto")


class UsageRelaySerializer(serializers.Serializer):
    live_session_id = serializers.CharField(max_length=160)
    response_id = serializers.CharField(max_length=120)
    model = serializers.CharField(max_length=80, required=False, allow_blank=True, default="")
    usage = serializers.JSONField()


class ExpectedRevisionSerializer(serializers.Serializer):
    expected_revision = serializers.IntegerField(min_value=1)


class SourcesSerializer(ExpectedRevisionSerializer):
    source_ids = serializers.ListField(child=serializers.CharField(max_length=40), max_length=5)


class ModulesSerializer(ExpectedRevisionSerializer):
    module_ids = serializers.ListField(child=serializers.CharField(max_length=40), max_length=6)


class AnswerSerializer(serializers.Serializer):
    client_event_id = serializers.CharField(min_length=1, max_length=64)
    question_id = serializers.CharField(min_length=1, max_length=64)
    answer_text = serializers.CharField(required=False, allow_blank=True, max_length=12_000)
    selected_options = serializers.ListField(child=serializers.CharField(max_length=40), required=False, max_length=5)


class ConfirmSerializer(ExpectedRevisionSerializer):
    edits = serializers.DictField(child=serializers.DictField(), required=False, default=dict)


class InterviewCollectionView(_BaseInterviewView):
    def get(self, request):
        session = get_current_session(request.user)
        if session is None:
            from .schema import MODULES
            return Response({"session": None, "available_sources": available_sources(), "module_catalog": [{"id": key, "label": value} for key, value in MODULES.items()]})
        return Response({"session": public_session(session)})

    def post(self, request):
        serializer = StartInterviewSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            session, created = start_interview(request.user, serializer.validated_data["trigger"])
            return Response({"session": public_session(session)}, status=status.HTTP_201_CREATED if created else status.HTTP_200_OK)
        except InterviewError as error:
            return self.handle_error(error)


class InterviewSourcesView(_BaseInterviewView):
    def get(self, request):
        return Response({"sources": available_sources()})


class InterviewDetailView(_BaseInterviewView):
    def get(self, request, session_id):
        session = self.get_session(request, session_id)
        if session is None:
            return Response({"error": "not_found"}, status=404)
        return Response({"session": public_session(session)})


class InterviewSourcesSelectView(_BaseInterviewView):
    def post(self, request, session_id):
        session = self.get_session(request, session_id)
        if session is None:
            return Response({"error": "not_found"}, status=404)
        serializer = SourcesSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            updated = select_sources(session, **serializer.validated_data)
            return Response({"session": public_session(updated)})
        except InterviewError as error:
            return self.handle_error(error)


class InterviewModulesView(_BaseInterviewView):
    def post(self, request, session_id):
        session = self.get_session(request, session_id)
        if session is None:
            return Response({"error": "not_found"}, status=404)
        serializer = ModulesSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            updated, job = configure_modules(session, **serializer.validated_data)
            return Response({"session": public_session(updated), "job_id": str(job.pk), "status": job.status}, status=202)
        except InterviewError as error:
            return self.handle_error(error)


class InterviewAnswersView(_BaseInterviewView):
    def post(self, request, session_id):
        session = self.get_session(request, session_id)
        if session is None:
            return Response({"error": "not_found"}, status=404)
        serializer = AnswerSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            result = submit_interview_answer(session, **serializer.validated_data)
            return Response(result, status=202)
        except InterviewError as error:
            return self.handle_error(error)


class InterviewActionView(_BaseInterviewView):
    action = None

    def post(self, request, session_id):
        session = self.get_session(request, session_id)
        if session is None:
            return Response({"error": "not_found"}, status=404)
        serializer = ExpectedRevisionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            updated = self.action(session, **serializer.validated_data)
            return Response({"session": public_session(updated)})
        except InterviewError as error:
            return self.handle_error(error)


class PauseInterviewView(InterviewActionView):
    action = staticmethod(pause_interview)


class ResumeInterviewView(InterviewActionView):
    action = staticmethod(resume_interview)


class CancelInterviewView(InterviewActionView):
    action = staticmethod(cancel_interview)


class ConfirmSummaryView(_BaseInterviewView):
    def post(self, request, session_id):
        session = self.get_session(request, session_id)
        if session is None:
            return Response({"error": "not_found"}, status=404)
        serializer = ConfirmSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            updated = confirm_summary(session, **serializer.validated_data)
            return Response({"session": public_session(updated)})
        except InterviewError as error:
            return self.handle_error(error)


# ---------------------------------------------------------------- voice-first (GPT-Live + Responses delegation)

class ToolCallSerializer(serializers.Serializer):
    live_session_id = serializers.CharField(max_length=160)
    call_id = serializers.CharField(max_length=120)
    name = serializers.CharField(max_length=40)
    arguments = serializers.JSONField(required=False, default=dict)


class ConsentSerializer(serializers.Serializer):
    use_existing_data = serializers.BooleanField()


class ForgetSerializer(serializers.Serializer):
    card_id = serializers.CharField(max_length=64)


class LiveInterviewStartView(_BaseInterviewView):
    def post(self, request):
        from .live import start_live_interview

        serializer = StartInterviewSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            mode = serializer.validated_data.get("mode")
            session, created = start_live_interview(request.user, serializer.validated_data["trigger"], mode=None if mode == "auto" else mode)
            payload = public_session(session)
            if history.enabled(session):
                payload["history"] = history.snapshot(session)
            return Response({"session": payload}, status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
                            headers={"Cache-Control": "no-store"})
        except InterviewError as error:
            return self.handle_error(error)


class ThreadSerializer(serializers.Serializer):
    expected = serializers.UUIDField()
    target = serializers.UUIDField(allow_null=True)


class ConversationView(_BaseInterviewView):
    def get(self, request, session_id):
        session = self.get_session(request, session_id)
        if not session or not history.enabled(session):
            return Response({"error": "history_unavailable"}, status=404)
        return Response({"threads": history.recent_threads(session)}, headers={"Cache-Control": "no-store"})

    def post(self, request, session_id):
        session = self.get_session(request, session_id)
        if not session:
            return Response({"error": "not_found"}, status=404)
        serializer = ThreadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            current = history.switch_thread(session, **serializer.validated_data)
        except InterviewError as error:
            return self.handle_error(error)
        return Response({"session": {**public_session(current), "history": history.snapshot(current)}},
                        headers={"Cache-Control": "no-store"})


class LiveMessageSerializer(serializers.Serializer):
    event_id = serializers.UUIDField()
    role = serializers.ChoiceField(choices=["user", "assistant"])
    text = serializers.CharField(max_length=2000)


class TranscriptSerializer(serializers.Serializer):
    live_session_id = serializers.CharField(max_length=160)
    thread_id = serializers.UUIDField()
    messages = LiveMessageSerializer(many=True, allow_empty=False, max_length=12)


class AssistantTranscriptView(_BaseInterviewView):
    @transaction.atomic
    def post(self, request, session_id):
        session = self.get_session(request, session_id)
        if not session:
            return Response({"error": "not_found"}, status=404)
        serializer = TranscriptSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        current = InterviewSession.objects.select_for_update().get(pk=session.pk, workspace=session.workspace)
        try:
            history.check_active(current, data["thread_id"])
        except InterviewError as error:
            return self.handle_error(error)
        event = _bound_live_event(request, current, data["live_session_id"])
        if not event or event.metadata.get("server_ended"):
            return Response({"error": "live_session_mismatch"}, status=409)
        for message in data["messages"]:
            history.record(current, **message)
        return Response({"ok": True})


class InterviewToolView(_BaseInterviewView):
    """Execute one function call the delegated backend model made; the browser relays it."""

    def post(self, request, session_id):
        from billing.models import AiUsageEvent

        from .live import execute_tool

        session = self.get_session(request, session_id)
        if session is None:
            return Response({"error": "not_found"}, status=404)
        serializer = ToolCallSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        live_event = AiUsageEvent.objects.filter(
            provider="openai", request_id=data["live_session_id"], user=request.user, workspace=session.workspace,
            service="realtime", status__in=["active", "usage_unconfirmed"],
        ).first()
        if live_event is None or live_event.metadata.get("server_ended") or live_event.metadata.get("interview_session_id") != str(session.pk):
            return Response({"error": "live_session_mismatch"}, status=409)
        try:
            output = execute_tool(session, name=data["name"], arguments=data["arguments"], call_id=data["call_id"])
        except InterviewError as error:
            # Give the model a usable error instead of failing the turn.
            if error.status < 500 and error.code in {"invalid_tool_arguments", "unknown_tool"}:
                session.refresh_from_db()
                return Response({"output": {"ok": False, "error": error.code}, "session": public_session(session)})
            return self.handle_error(error)
        session.refresh_from_db()
        return Response({"output": output, "session": public_session(session)})


def _bound_live_event(request, session, live_session_id):
    from billing.models import AiUsageEvent

    live_event = AiUsageEvent.objects.filter(
        provider="openai", request_id=live_session_id, user=request.user, workspace=session.workspace,
        service="realtime", status__in=["active", "usage_unconfirmed"],
    ).first()
    if live_event is None or live_event.metadata.get("interview_session_id") != str(session.pk):
        return None
    return live_event


class InterviewUsageView(_BaseInterviewView):
    """Token usage of a delegated turn, relayed by the browser from the live data channel."""

    def post(self, request, session_id):
        from .live import record_delegate_usage

        session = self.get_session(request, session_id)
        if session is None:
            return Response({"error": "not_found"}, status=404)
        serializer = UsageRelaySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        if _bound_live_event(request, session, data["live_session_id"]) is None:
            return Response({"error": "live_session_mismatch"}, status=409)
        try:
            totals = record_delegate_usage(session, live_session_id=data["live_session_id"], response_id=data["response_id"], model=data["model"], usage=data["usage"])
        except InterviewError as error:
            return self.handle_error(error)
        return Response({"totals": totals})


class ChatSerializer(serializers.Serializer):
    text = serializers.CharField(max_length=2000)
    thread_id = serializers.UUIDField(required=False)


class InterviewChatView(_BaseInterviewView):
    """Text chat with the assistant (no GPT-Live): the delegated model runs here with the same tools."""

    def post(self, request, session_id):
        from .chat import chat_turn

        session = self.get_session(request, session_id)
        if session is None:
            return Response({"error": "not_found"}, status=404)
        serializer = ChatSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            if expected := serializer.validated_data.get("thread_id"):
                history.check_active(session, expected)
            result = chat_turn(session, serializer.validated_data["text"])
        except InterviewError as error:
            return self.handle_error(error)
        session.refresh_from_db()
        return Response({**result, "session": public_session(session)})


class InterviewReviewView(_BaseInterviewView):
    """The user tapped «مرور و ذخیره»: open the summary of drafted cards without waiting for the model."""

    def post(self, request, session_id):
        from django.db import transaction

        from .live import _finish

        session = self.get_session(request, session_id)
        if session is None:
            return Response({"error": "not_found"}, status=404)
        with transaction.atomic():
            current = InterviewSession.objects.select_for_update().get(pk=session.pk, workspace=session.workspace)
            if current.state != InterviewSession.STATE_INTERVIEWING:
                return Response({"error": "invalid_interview_state"}, status=409)
            checkpoint = dict(current.checkpoint or {})
            _finish(current, {"reason": "user_stopped"}, checkpoint)
            current.checkpoint = checkpoint
            current.revision += 1
            current.save()
        return Response({"session": public_session(current)})


class InterviewConsentView(_BaseInterviewView):
    def post(self, request, session_id):
        from .live import set_consent

        session = self.get_session(request, session_id)
        if session is None:
            return Response({"error": "not_found"}, status=404)
        serializer = ConsentSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            current = set_consent(session, **serializer.validated_data)
            payload = public_session(current)
            if history.enabled(current):
                payload["history"] = history.snapshot(current)
            return Response({"session": payload})
        except InterviewError as error:
            return self.handle_error(error)


class InterviewForgetView(_BaseInterviewView):
    def post(self, request, session_id):
        from .live import forget_card

        session = self.get_session(request, session_id)
        if session is None:
            return Response({"error": "not_found"}, status=404)
        serializer = ForgetSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            return Response({"session": public_session(forget_card(session, **serializer.validated_data))})
        except InterviewError as error:
            return self.handle_error(error)


class InterviewContinueView(_BaseInterviewView):
    def post(self, request, session_id):
        from .live import resume_live

        session = self.get_session(request, session_id)
        if session is None:
            return Response({"error": "not_found"}, status=404)
        try:
            return Response({"session": public_session(resume_live(session))})
        except InterviewError as error:
            return self.handle_error(error)
