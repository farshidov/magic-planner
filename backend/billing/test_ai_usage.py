from types import SimpleNamespace

from workgraph.testing import bind_fixture_owner
from django.test import SimpleTestCase, TestCase, override_settings


class AiPricingTests(SimpleTestCase):
    def test_unknown_price_and_missing_usage_are_not_zero_cost(self):
        from billing.ai_pricing import calculate_cost_microusd

        self.assertIsNone(calculate_cost_microusd("unknown-model", {"input_tokens": 1}))
        self.assertIsNone(calculate_cost_microusd("gpt-6-luna", None))
        self.assertIsNone(calculate_cost_microusd("gpt-6-luna", {"input_tokens": 1}))

    def test_calculates_token_cost_with_cached_and_cache_write_tokens(self):
        from billing.ai_pricing import calculate_cost_microusd

        usage = SimpleNamespace(
            input_tokens=1_000_000,
            output_tokens=100_000,
            cached_input_tokens=200_000,
            cache_write_tokens=100_000,
        )
        self.assertEqual(
            calculate_cost_microusd("gpt-6-luna", usage),
            134_500,
        )

    def test_calculates_duration_cost_without_rounding_minutes(self):
        from billing.ai_pricing import calculate_cost_microusd

        self.assertEqual(
            calculate_cost_microusd("gpt-live-1", SimpleNamespace(duration_seconds=30)),
            25_000,
        )


class AiUsageEventTests(TestCase):
    def test_records_user_model_tokens_and_cost_idempotently(self):
        from django.contrib.auth import get_user_model
        from graph.models import Workspace
        from billing.ai_usage import record_usage_event
        from billing.models import AiUsageEvent

        user = get_user_model().objects.create_user(username="usage@example.test", email="usage@example.test")
        bind_fixture_owner(user)
        workspace = Workspace.objects.create(owner=user)
        kwargs = {
            "user": user,
            "workspace": workspace,
            "provider": "openai",
            "service": "llm",
            "model": "gpt-6-luna",
            "request_id": "request-1",
            "usage": {
                "input_tokens": 100,
                "output_tokens": 50,
                "reasoning_tokens": 20,
                "cached_input_tokens": 10,
                "cache_write_tokens": 0,
            },
        }
        first = record_usage_event(**kwargs)
        second = record_usage_event(**kwargs)
        self.assertEqual(first.pk, second.pk)
        row = AiUsageEvent.objects.get(pk=first.pk)
        self.assertEqual(row.input_tokens, 100)
        self.assertEqual(row.output_tokens, 50)
        self.assertEqual(row.reasoning_tokens, 20)
        self.assertGreater(row.cost_microusd, 0)

    def test_realtime_session_is_finalized_from_server_duration(self):
        from datetime import timedelta
        from django.contrib.auth import get_user_model
        from django.utils import timezone
        from graph.models import Workspace
        from billing.ai_usage import finish_realtime_usage, start_realtime_usage
        from billing.models import AiUsageEvent

        user = get_user_model().objects.create_user(username="live@example.test", email="live@example.test")
        bind_fixture_owner(user)
        workspace = Workspace.objects.create(owner=user)
        event = start_realtime_usage(user=user, workspace=workspace, model="gpt-live-1", session_id="live-1")
        self.assertEqual(event.status, "usage_unconfirmed")
        finished = finish_realtime_usage("live-1", ended_at=event.created_at + timedelta(seconds=30))
        self.assertEqual(finished.status, "usage_unconfirmed")
        self.assertEqual(finished.duration_seconds, 30)
        self.assertEqual(finished.cost_microusd, 25_000)
        self.assertEqual(AiUsageEvent.objects.filter(request_id="live-1").count(), 1)

    def test_client_terminal_usage_is_not_provider_receipt(self):
        from datetime import timedelta
        from django.contrib.auth import get_user_model
        from graph.models import Workspace
        from billing.ai_usage import finish_realtime_usage, start_realtime_usage

        user = get_user_model().objects.create_user(username="live-confirmed@example.test", email="live-confirmed@example.test")
        bind_fixture_owner(user)
        workspace = Workspace.objects.create(owner=user)
        event = start_realtime_usage(user=user, workspace=workspace, model="gpt-live-1", session_id="live-2")
        finished = finish_realtime_usage(
            "live-2",
            ended_at=event.created_at + timedelta(seconds=30),
            terminal_usage={"input_tokens": 2, "output_tokens": 3, "total_tokens": 5},
        )
        self.assertEqual(finished.status, "usage_unconfirmed")
        self.assertEqual(finished.usage_source, "server_timed")
        self.assertIsNone(finished.input_tokens)

    def test_realtime_daily_aggregate_counts_and_sums_each_session_once(self):
        from datetime import timedelta
        from django.contrib.auth import get_user_model
        from graph.models import Workspace
        from billing.ai_usage import finish_realtime_usage, start_realtime_usage
        from billing.models import AiUsageDay

        user = get_user_model().objects.create_user(username="two@example.test")
        bind_fixture_owner(user)
        workspace = Workspace.objects.create(owner=user)
        first = start_realtime_usage(user=user, workspace=workspace, model="gpt-live-1", session_id="one")
        second = start_realtime_usage(user=user, workspace=workspace, model="gpt-live-1", session_id="two")
        finish_realtime_usage("one", ended_at=first.created_at + timedelta(seconds=30))
        finish_realtime_usage("two", ended_at=second.created_at + timedelta(seconds=60))
        finish_realtime_usage("one", ended_at=first.created_at + timedelta(seconds=40))
        daily = AiUsageDay.objects.get(user=user)
        self.assertEqual(daily.request_count, 2)
        self.assertEqual(daily.duration_seconds, 90)
        self.assertEqual(daily.cost_microusd, 75_000)

    def test_workspace_owner_must_match_receipt_user(self):
        from django.contrib.auth import get_user_model
        from graph.models import Workspace
        from billing.ai_usage import record_usage_event

        owner = get_user_model().objects.create_user(username="owner@example.test")
        other = get_user_model().objects.create_user(username="other@example.test")
        bind_fixture_owner(owner)
        workspace = Workspace.objects.create(owner=owner)
        with self.assertRaises(ValueError):
            record_usage_event(user=other, workspace=workspace, provider="openai", service="llm", model="gpt-6-luna")

    def test_trusted_terminal_updates_aggregate_after_client_close(self):
        from datetime import timedelta
        from django.contrib.auth import get_user_model
        from graph.models import Workspace
        from billing.ai_usage import finish_realtime_usage, start_realtime_usage
        from billing.models import AiUsageDay

        user = get_user_model().objects.create_user(username="trusted@example.test")
        bind_fixture_owner(user)
        workspace = Workspace.objects.create(owner=user)
        event = start_realtime_usage(user=user, workspace=workspace, model="gpt-live-1", session_id="trusted")
        ended_at = event.created_at + timedelta(seconds=30)
        finish_realtime_usage("trusted", ended_at=ended_at)
        result = finish_realtime_usage("trusted", ended_at=ended_at, trusted_provider=True,
                                       terminal_usage={"input_tokens": 10, "output_tokens": 5})
        self.assertEqual(result.status, "complete")
        daily = AiUsageDay.objects.get(user=user)
        self.assertEqual((daily.request_count, daily.input_tokens, daily.output_tokens), (1, 10, 5))
        self.assertEqual(daily.duration_seconds, 30)
        self.assertEqual(daily.cost_microusd, 25_000)

    def test_failed_call_has_unknown_cost(self):
        from django.contrib.auth import get_user_model
        from graph.models import Workspace
        from billing.ai_usage import record_usage_event

        user = get_user_model().objects.create_user(username="failed@example.test")
        bind_fixture_owner(user)
        event = record_usage_event(user=user, workspace=Workspace.objects.create(owner=user),
                                   provider="openai", service="llm", model="gpt-6-luna", status="failed",
                                   error_code="provider_timeout")
        self.assertEqual(event.status, "failed")
        self.assertEqual(event.error_code, "provider_timeout")
        self.assertIsNone(event.cost_microusd)
