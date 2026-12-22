from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase, override_settings
from typesafe_sdk import TypeSafeBadRequestError

from .client import evaluate_state


@override_settings(TYPESAFE_API_KEY="fixture-key", TYPESAFE_LONG_CONTEXT=True)
class ContextSelectionTests(SimpleTestCase):
    @patch("typesafe_sdk.TypeSafeClient")
    def test_long_context_flag_does_not_send_header_for_normal_context(self, client):
        client.return_value.__enter__.return_value.system_one.return_value = SimpleNamespace(answers={})
        evaluate_state({"text": "کار کوتاه"}, {})
        self.assertNotIn("headers", client.call_args.kwargs)

    @patch("typesafe_sdk.TypeSafeClient")
    def test_long_context_only_follows_definitive_normal_context_limit(self, client):
        error = TypeSafeBadRequestError(400, {"error": {"code": "context_length_exceeded", "message": "Maximum context length exceeded"}}, {})
        client.return_value.__enter__.return_value.system_one.side_effect = [error, SimpleNamespace(answers={})]
        evaluate_state({"text": "محتوا"}, {})
        self.assertEqual(client.call_count, 2)
        self.assertNotIn("headers", client.call_args_list[0].kwargs)
        self.assertEqual(client.call_args_list[1].kwargs["headers"], {"TypeSafe-Danger-Zone-Long-Context": "true"})

    @override_settings(TYPESAFE_LONG_CONTEXT=False)
    @patch("typesafe_sdk.TypeSafeClient")
    def test_disabled_long_context_never_retries(self, client):
        client.return_value.__enter__.return_value.system_one.side_effect = TypeSafeBadRequestError(400, {"error": {"code": "context_length_exceeded"}}, {})
        with self.assertRaises(TypeSafeBadRequestError):
            evaluate_state({}, {})
        self.assertEqual(client.call_count, 1)

    @patch("typesafe_sdk.TypeSafeClient")
    def test_other_bad_request_does_not_retry(self, client):
        client.return_value.__enter__.return_value.system_one.side_effect = TypeSafeBadRequestError(400, {"error": {"code": "invalid_question"}}, {})
        with self.assertRaises(TypeSafeBadRequestError):
            evaluate_state({}, {})
        self.assertEqual(client.call_count, 1)
