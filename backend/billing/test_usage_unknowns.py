from workgraph.testing import bind_fixture_owner
from django.contrib.auth import get_user_model
from django.test import TestCase

from graph.models import Workspace
from .ai_usage import finish_realtime_usage, record_usage_event, start_realtime_usage
from .models import AiUsageDay


class UnknownUsageTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="unknown-usage")
        bind_fixture_owner(self.user)
        self.workspace = Workspace.objects.create(owner=self.user)

    def test_missing_usage_remains_unknown_in_receipt_and_daily_aggregate(self):
        event = record_usage_event(user=self.user, workspace=self.workspace, provider="openai", service="llm", model="gpt-6-luna", usage=None)
        self.assertIsNone(event.input_tokens)
        self.assertIsNone(event.output_tokens)
        self.assertIsNone(event.duration_seconds)
        self.assertIsNone(event.cost_microusd)
        daily = AiUsageDay.objects.get()
        self.assertEqual(daily.unknown_usage_count, 1)
        self.assertEqual(daily.unpriced_count, 1)
        self.assertEqual(daily.unconfirmed_count, 1)

    def test_partial_usage_is_not_falsely_completed_or_zero_output(self):
        event = record_usage_event(user=self.user, workspace=self.workspace, provider="openai", service="llm", model="gpt-6-luna", usage={"input_tokens": 10}, call_duration_ms=15)
        self.assertEqual(event.input_tokens, 10)
        self.assertIsNone(event.output_tokens)
        self.assertEqual(event.call_duration_ms, 15)
        self.assertEqual(event.status, "usage_unconfirmed")
        self.assertIsNone(event.cost_microusd)

    def test_webrtc_initialization_minimum_is_not_added_to_elapsed_duration(self):
        from datetime import timedelta
        event = start_realtime_usage(user=self.user, workspace=self.workspace, model="gpt-live-1", session_id="minimum-initialization")
        finished = finish_realtime_usage(event.request_id, ended_at=event.created_at + timedelta(seconds=2))
        self.assertEqual(finished.duration_seconds, 2)
        self.assertEqual(finished.cost_microusd, 12500)
        self.assertEqual(finished.status, "usage_unconfirmed")

    def test_terminal_provider_duration_does_not_invent_token_measurements(self):
        event = start_realtime_usage(user=self.user, workspace=self.workspace, model="gpt-live-1", session_id="provider-terminal")
        finished = finish_realtime_usage(event.request_id, terminal_usage={}, trusted_provider=True)
        self.assertEqual(finished.status, "complete")
        self.assertIsNone(finished.input_tokens)
        self.assertIsNone(finished.output_tokens)
        self.assertIsNone(finished.total_tokens)
