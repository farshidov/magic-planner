from django.test import SimpleTestCase, override_settings


class ModelRouterTests(SimpleTestCase):
    @override_settings(
        OPENAI_LLM_MODEL_EASY="gpt-6-luna",
        OPENAI_LLM_MODEL_MEDIUM="gpt-6.1-terra",
        OPENAI_LLM_MODEL_HARD="gpt-6.1-sol",
        OPENAI_LLM_MAX_TIER="medium",
    )
    def test_hard_request_is_capped_at_medium(self):
        from ai.router import choose_model

        result = choose_model("hard")
        self.assertEqual(result.requested_tier, "hard")
        self.assertEqual(result.selected_tier, "medium")
        self.assertEqual(result.model, "gpt-6.1-terra")

    @override_settings(OPENAI_LLM_MODEL_EASY="gpt-6-luna", OPENAI_LLM_MAX_TIER="medium")
    def test_retry_escalates_easy_to_medium(self):
        from ai.router import choose_model

        result = choose_model("easy", attempt=2)
        self.assertEqual(result.model, "gpt-6.1-terra")

    def test_openai_usage_normalization_keeps_cache_and_reasoning_details(self):
        from graph.attach_llm import normalize_openai_usage

        result = normalize_openai_usage({
            "input_tokens": 100,
            "input_tokens_details": {"cached_tokens": 20, "cache_write_tokens": 5},
            "output_tokens": 40,
            "output_tokens_details": {"reasoning_tokens": 12},
            "total_tokens": 140,
        })
        self.assertEqual(result["cached_input_tokens"], 20)
        self.assertEqual(result["cache_write_tokens"], 5)
        self.assertEqual(result["reasoning_tokens"], 12)
