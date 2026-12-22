from unittest.mock import patch
from io import BytesIO
from urllib.error import HTTPError

from workgraph.testing import bind_fixture_owner
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings

from billing.models import AiUsageEvent
from graph.attach_llm import AttachLLMError, complete_json_result, normalize_openai_usage
from graph.models import Workspace


@override_settings(OPENAI_API_KEY="test-key")
class ProviderRuntimeTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="provider@example.test")
        bind_fixture_owner(self.user)
        self.workspace = Workspace.objects.create(owner=self.user)

    def invoke(self):
        from ai.runtime import usage_scope
        with usage_scope(self.workspace, decision_key="test.route", correlation_id="corr"):
            return complete_json_result(model="gpt-6-luna", effort="medium", messages=[])

    def test_normalizes_chat_usage_and_preserves_absence(self):
        self.assertIsNone(normalize_openai_usage(None))
        usage = normalize_openai_usage({"prompt_tokens": 10, "completion_tokens": 6,
            "prompt_tokens_details": {"cached_tokens": 2},
            "completion_tokens_details": {"reasoning_tokens": 4}})
        self.assertEqual((usage["input_tokens"], usage["output_tokens"], usage["total_tokens"]), (10, 6, 16))
        self.assertEqual((usage["cached_input_tokens"], usage["reasoning_tokens"]), (2, 4))

    @patch("graph.attach_llm._post")
    def test_sparse_cache_breakdown_is_unknown_not_measured_zero(self, post):
        for ordinal, details in enumerate(({}, {"input_tokens_details": {"cached_tokens": 0}})):
            post.return_value = {"id": f"sparse-{ordinal}", "output_text": "{}", "usage": {"input_tokens": 100, "output_tokens": 10, **details}}
            self.invoke()
            event = AiUsageEvent.objects.get(request_id=f"sparse-{ordinal}")
            self.assertIsNone(event.reasoning_tokens)
            self.assertIsNone(event.cache_write_tokens)
            self.assertIsNone(event.cost_microusd)
            self.assertEqual(event.status, "usage_unconfirmed")
            if ordinal == 0:
                self.assertIsNone(event.cached_input_tokens)

    @patch("graph.attach_llm._post")
    def test_explicit_cache_zeros_are_priced_without_inventing_reasoning(self, post):
        post.return_value = {"id": "cache-zeros", "output_text": "{}", "usage": {"input_tokens": 100, "output_tokens": 10, "input_tokens_details": {"cached_tokens": 0, "cache_write_tokens": 0}}}
        self.invoke()
        event = AiUsageEvent.objects.get(request_id="cache-zeros")
        self.assertEqual(event.status, "complete")
        self.assertIsNone(event.reasoning_tokens)
        self.assertEqual(event.cost_microusd, 15)

    @patch("graph.attach_llm._post")
    def test_missing_usage_is_recorded_before_output_parsing(self, post):
        post.return_value = {"id": "receipt-1", "model": "gpt-6-luna", "output": []}
        with self.assertRaises(AttachLLMError):
            self.invoke()
        event = AiUsageEvent.objects.get()
        self.assertEqual(event.status, "usage_unconfirmed")
        self.assertIsNone(event.cost_microusd)
        self.assertEqual(event.decision_key, "test.route")
        self.assertEqual(post.call_count, 1)

    @patch("graph.attach_llm._post")
    def test_timeout_never_falls_back_and_records_failure(self, post):
        post.side_effect = AttachLLMError("private detail", status=502)
        with self.assertRaises(AttachLLMError):
            self.invoke()
        self.assertEqual(post.call_count, 1)
        event = AiUsageEvent.objects.get()
        self.assertEqual(event.status, "failed")
        self.assertIsNone(event.cost_microusd)
        self.assertNotIn("private detail", event.error_code)

    @patch("graph.attach_llm._post")
    def test_404_fallback_records_each_call_and_chat_usage(self, post):
        post.side_effect = [AttachLLMError("not found", status=404, endpoint_not_supported=True), {
            "id": "chat-1", "model": "gpt-6-luna", "choices": [{"message": {"content": "{}"}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 6}}]
        result = self.invoke()
        self.assertTrue(result.ledger_recorded)
        self.assertEqual(post.call_count, 2)
        self.assertEqual(AiUsageEvent.objects.count(), 2)
        self.assertEqual(AiUsageEvent.objects.get(request_id="chat-1").total_tokens, 16)

    @patch("graph.attach_llm._post")
    def test_model_not_found_does_not_fallback(self, post):
        post.side_effect = AttachLLMError("model not found", status=404)
        with self.assertRaises(AttachLLMError):
            self.invoke()
        self.assertEqual(post.call_count, 1)

    @patch("graph.attach_llm._post")
    def test_unsupported_parameter_retries_only_explicit_chat_reasoning_effort(self, post):
        post.side_effect = [AttachLLMError("unsupported", status=400, unsupported_schema=True),
                            AttachLLMError("unsupported", status=400, unsupported_reasoning_effort=True),
                            {"id": "chat-2", "output_text": "{}", "usage": {"input_tokens": 0, "output_tokens": 0}}]
        self.invoke()
        self.assertEqual(post.call_count, 3)
        self.assertNotIn("reasoning_effort", post.call_args.args[1])
        self.assertEqual(AiUsageEvent.objects.count(), 3)

    @patch("graph.attach_llm._post")
    def test_unusable_usage_still_produces_unconfirmed_receipt(self, post):
        post.return_value = {"id": "bad-usage", "output_text": "{}", "usage": {"input_tokens": "invalid"}}
        result = self.invoke()
        self.assertIsNone(result.usage)
        self.assertEqual(AiUsageEvent.objects.get().status, "usage_unconfirmed")

    @patch("graph.attach_llm.urllib.request.urlopen")
    def test_http_error_does_not_expose_provider_body(self, urlopen):
        urlopen.side_effect = HTTPError("https://example.test", 429, "error", {},
                                      BytesIO(b'{"error":{"message":"secret prompt"}}'))
        with self.assertRaises(AttachLLMError) as caught:
            self.invoke()
        self.assertNotIn("secret prompt", str(caught.exception))
        self.assertEqual(urlopen.call_count, 1)
        self.assertEqual(AiUsageEvent.objects.get().error_code, "http_429")

    @patch("graph.attach_llm._post")
    def test_successful_output_with_explicit_zero_usage_is_priced(self, post):
        post.return_value = {"id": "zero", "output_text": "{}", "model": "gpt-6-luna",
                             "usage": {"input_tokens": 0, "output_tokens": 0}}
        self.invoke()
        event = AiUsageEvent.objects.get()
        self.assertEqual(event.status, "complete")
        self.assertEqual(event.cost_microusd, 0)
