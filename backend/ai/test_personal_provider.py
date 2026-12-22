import json
from unittest.mock import patch

from django.test import SimpleTestCase, override_settings


@override_settings(OPENAI_API_KEY="test-key")
class PersonalProviderTests(SimpleTestCase):
    def test_responses_request_uses_strict_schema_and_requested_effort(self):
        from ai.personal_provider import complete_personal_json

        schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"], "additionalProperties": False}
        with patch("ai.personal_provider._post", return_value={"id": "resp_1", "model": "gpt-6-luna", "output_text": '{"ok":true}', "usage": {"input_tokens": 4, "output_tokens": 3}}) as post, patch("ai.runtime.check_provider_guard") as guard, patch("ai.runtime.record_provider_receipt", return_value=True) as receipt:
            result = complete_personal_json(model="gpt-6-luna", effort="low", instructions="Extract.", payload={"text": "hi"}, schema=schema)

        body = post.call_args.args[0]
        self.assertEqual(body["reasoning"], {"effort": "low"})
        self.assertEqual(body["text"]["format"]["type"], "json_schema")
        self.assertTrue(body["text"]["format"]["strict"])
        self.assertEqual(body["text"]["format"]["schema"], schema)
        self.assertEqual(result.json, {"ok": True})
        self.assertEqual(result.model, "gpt-6-luna")
        guard.assert_called_once()
        receipt.assert_called_once()

    def test_missing_api_key_fails_without_provider_call(self):
        from ai.personal_provider import PersonalProviderError, complete_personal_json

        schema = {"type": "object", "properties": {}, "required": [], "additionalProperties": False}
        with override_settings(OPENAI_API_KEY=""), patch("ai.personal_provider._post") as post:
            with self.assertRaises(PersonalProviderError) as error:
                complete_personal_json(model="gpt-6-luna", effort="medium", instructions="", payload={}, schema=schema)
        self.assertEqual(error.exception.code, "provider_unavailable")
        post.assert_not_called()

    def test_invalid_model_json_is_rejected_and_receipt_recorded(self):
        from ai.personal_provider import PersonalProviderError, complete_personal_json

        schema = {"type": "object", "properties": {}, "required": [], "additionalProperties": False}
        with patch("ai.personal_provider._post", return_value={"id": "resp_2", "model": "gpt-6-luna", "output_text": "not json", "usage": {}}), patch("ai.runtime.record_provider_receipt") as receipt:
            with self.assertRaises(PersonalProviderError) as error:
                complete_personal_json(model="gpt-6-luna", effort="medium", instructions="", payload={}, schema=schema)
        self.assertEqual(error.exception.code, "invalid_response")
        receipt.assert_called_once()

    def test_provider_error_is_not_retried_or_reasoning_downgraded(self):
        from ai.personal_provider import PersonalProviderError, complete_personal_json

        schema = {"type": "object", "properties": {}, "required": [], "additionalProperties": False}
        with patch("ai.personal_provider._post", side_effect=RuntimeError("provider")) as post, patch("ai.runtime.record_provider_receipt") as receipt:
            with self.assertRaises(PersonalProviderError):
                complete_personal_json(model="gpt-6.1-terra", effort="high", instructions="", payload={}, schema=schema)
        post.assert_called_once()
        receipt.assert_called_once()
