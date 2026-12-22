from concurrent.futures import ThreadPoolExecutor
from datetime import date
import time
from threading import Event
from types import SimpleNamespace
from unittest import skipUnless
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import DatabaseError, close_old_connections, connection, transaction
from django.test import TransactionTestCase
from django.test import override_settings
from django.utils import timezone

from billing.ai_usage import record_usage_event
from billing.models import AiUsageDay, AiUsageEvent
from analytics.models import WorkspaceFeatureFlag
from graph.models import WorkItem, Workspace
from jobs.services import database_context

from .models import DecisionAttempt, DecisionSignal


@skipUnless(connection.vendor == "postgresql", "PostgreSQL RLS/concurrency only")
class DecisionRlsTests(TransactionTestCase):
    def setUp(self):
        self.set_tenant(None, staff=True)
        self.first = get_user_model().objects.create_user(username="decision-rls-first")
        self.second = get_user_model().objects.create_user(username="decision-rls-second")
        self.first_workspace = Workspace.objects.create(owner=self.first)
        self.second_workspace = Workspace.objects.create(owner=self.second)
        for user, workspace in ((self.first, self.first_workspace), (self.second, self.second_workspace)):
            DecisionAttempt.objects.create(workspace=workspace, requested_by=user, decision_key="work.create")
            DecisionSignal.objects.create(workspace=workspace, user=user, decision_key="work.create", source="explicit")
            record_usage_event(workspace=workspace, user=user, provider="openai", service="llm", model="gpt-6-luna", usage={"input_tokens": 10, "output_tokens": 10}, request_id=f"fixture-{user.pk}")

    def set_tenant(self, user, *, staff=False):
        with connection.cursor() as cursor:
            cursor.execute("SELECT set_config('app.user_id', %s, false), set_config('app.is_staff', %s, false)", [str(user.pk) if user else "", "1" if staff else "0"])

    def tearDown(self):
        self.set_tenant(None, staff=True)
        super().tearDown()

    def test_database_scope_and_cross_owner_coherence(self):
        self.set_tenant(self.first)
        self.assertEqual(DecisionAttempt.objects.count(), 1)
        self.assertEqual(DecisionSignal.objects.count(), 1)
        self.assertEqual(AiUsageEvent.objects.count(), 1)
        self.assertEqual(AiUsageDay.objects.count(), 1)
        for model, values in (
            (DecisionAttempt, {"workspace": self.first_workspace, "requested_by": self.second, "decision_key": "bad"}),
            (DecisionSignal, {"workspace": self.first_workspace, "user": self.second, "decision_key": "bad", "source": "explicit"}),
            (AiUsageEvent, {"workspace": self.first_workspace, "user": self.second, "provider": "openai", "service": "llm", "model": "gpt-6-luna"}),
        ):
            with self.assertRaises(DatabaseError), transaction.atomic():
                model.objects.create(**values)
        self.set_tenant(self.second)
        self.assertEqual(DecisionAttempt.objects.get().requested_by_id, self.second.pk)

    def test_concurrent_receipts_aggregate_without_lost_increments(self):
        def write_receipts(worker):
            close_old_connections()
            try:
                with database_context(user_id=self.first.pk):
                    for ordinal in range(5):
                        record_usage_event(workspace=self.first_workspace, user=self.first, provider="openai", service="llm", model="gpt-6-luna", request_id=f"concurrent-{worker}-{ordinal}", usage={"input_tokens": 100, "output_tokens": 20})
            finally:
                close_old_connections()
        with ThreadPoolExecutor(max_workers=2) as executor:
            list(executor.map(write_receipts, range(2)))
        self.set_tenant(self.first)
        aggregate = AiUsageDay.objects.get()
        self.assertEqual(aggregate.request_count, 11)
        self.assertEqual(aggregate.input_tokens, 1010)
        self.assertEqual(aggregate.output_tokens, 210)

    @override_settings(TYPESAFE_API_KEY="fixture-only", TYPESAFE_MODEL="jev-1.14.0")
    @patch("semantic_judgments.tasks.evaluate_must_win_shadow_task.apply_async")
    @patch("typesafe_sdk.TypeSafeClient")
    def test_worker_sdk_receipt_has_tenant_without_request_middleware(self, client_class, dispatch):
        from .services import enqueue_must_win_shadow, evaluate_must_win_shadow
        from .models import SemanticJudgment

        self.set_tenant(self.first)
        WorkspaceFeatureFlag.objects.create(workspace=self.first_workspace, key="jev_semantics", enabled=True)
        objective = WorkItem.objects.create(workspace=self.first_workspace, title="هدف", okr_level="objective")
        key_result = WorkItem.objects.create(workspace=self.first_workspace, title="نتیجه", okr_level="key_result", parent=objective)
        initiative = WorkItem.objects.create(workspace=self.first_workspace, title="ابتکار", okr_level="initiative", parent=key_result)
        task = WorkItem.objects.create(workspace=self.first_workspace, title="تماس با مشتری", okr_level="task", parent=initiative)
        row = enqueue_must_win_shadow(self.first_workspace, self.first, task, date(2026, 11, 14))
        self.assertIsNotNone(row)
        client_class.return_value.__enter__.return_value.system_one.return_value = SimpleNamespace(
            model="jev-1.14.0", answers={}, usage=SimpleNamespace(input_tokens=37, output_tokens=3),
        )
        self.set_tenant(None)
        self.assertTrue(evaluate_must_win_shadow(judgment_id=row.pk, workspace_id=self.first_workspace.pk, user_id=self.first.pk, task_id=task.pk, day="2026-11-14"))
        self.set_tenant(self.first)
        row.refresh_from_db()
        self.assertEqual(row.status, SemanticJudgment.STATUS_COMPLETE)
        receipt = AiUsageEvent.objects.get(provider="typesafe", correlation_id=str(row.pk))
        self.assertEqual(receipt.input_tokens, 37)
        self.assertEqual(receipt.status, "complete")
        self.assertIsNotNone(receipt.call_duration_ms)

    @override_settings(GLOBAL_AI_DAILY_CAP=1, ENFORCE_PLAN_LIMITS=False)
    def test_concurrent_provider_bound_requests_cannot_share_one_quota_unit(self):
        from django.http import HttpResponse
        from django.test import RequestFactory
        from accounts.middleware import UsageMeterMiddleware
        from billing.models import UsageDay

        self.set_tenant(self.first)
        self.first.is_staff = True
        self.first.save(update_fields=["is_staff"])
        UsageDay.objects.create(user=self.first, day=timezone.localdate())
        outgoing = []

        def provider_call(request):
            outgoing.append(request.path)
            time.sleep(0.2)
            return HttpResponse("provider_called")

        def provider_request(worker):
            close_old_connections()
            try:
                with database_context(user_id=self.first.pk):
                    request = RequestFactory().post("/api/audio/transcribe/")
                    request.user = self.first
                    return UsageMeterMiddleware(provider_call)(request).status_code
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as executor:
            statuses = sorted(executor.map(provider_request, range(2)))
        self.assertEqual(statuses, [200, 429])
        self.assertEqual(len(outgoing), 1)
        self.assertEqual(UsageDay.objects.get(user=self.first).ai_count, 1)

    def test_session_end_between_lookup_and_claim_prevents_provider_delivery(self):
        from rest_framework.test import APIRequestFactory, force_authenticate
        from billing.ai_usage import start_realtime_usage
        from graph.idempotency import replay_or_lock
        from graph.models import IdempotencyRecord
        from graph.views import coach_realtime_delegate_view, coach_realtime_end_view

        self.set_tenant(self.first)
        self.first.is_staff = True
        self.first.save(update_fields=["is_staff"])
        start_realtime_usage(user=self.first, workspace=self.first_workspace, model="gpt-live-1", session_id="interleaved-session")
        lookup_finished = Event()
        end_finished = Event()

        def pause_before_workspace_lock(*args, **kwargs):
            lookup_finished.set()
            if not end_finished.wait(5):
                raise RuntimeError("session_end_barrier_timeout")
            return replay_or_lock(*args, **kwargs)

        def delegate_request():
            close_old_connections()
            try:
                with database_context(user_id=self.first.pk):
                    request = APIRequestFactory().post("/api/coach/realtime/delegate/", {
                        "session_id": "interleaved-session", "delegation_id": "interleaved-turn", "text": "کار جدید اضافه کن", "history": [],
                    }, format="json")
                    force_authenticate(request, self.first)
                    return coach_realtime_delegate_view(request).status_code
            finally:
                close_old_connections()

        with patch("graph.views.replay_or_lock", side_effect=pause_before_workspace_lock), patch("graph.views.classify_live_delegation", return_value=("talk", "پاسخ", SimpleNamespace(ledger_recorded=True))) as provider:
            with ThreadPoolExecutor(max_workers=1) as executor:
                future = executor.submit(delegate_request)
                try:
                    self.assertTrue(lookup_finished.wait(5))
                    request = APIRequestFactory().post("/api/coach/realtime/end/", {"session_id": "interleaved-session"}, format="json")
                    force_authenticate(request, self.first)
                    self.assertEqual(coach_realtime_end_view(request).status_code, 200)
                finally:
                    end_finished.set()
                self.assertIn(future.result(timeout=5), [404, 409])
            provider.assert_not_called()
        self.assertFalse(IdempotencyRecord.objects.filter(workspace=self.first_workspace, operation="live.delegate", completed_at__isnull=True).exists())
