from unittest.mock import patch
import requests
import io
import wave

from workgraph.testing import bind_fixture_owner
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from rest_framework.test import APIRequestFactory, force_authenticate

from billing.models import AiUsageEvent


class TranscriptionTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="voice@test.local", is_staff=True)
        bind_fixture_owner(self.user)
        self.factory = APIRequestFactory()

    def post_audio(self, audio, duration="5"):
        from graph.transcription_views import transcribe_view

        request = self.factory.post("/api/audio/transcribe/", {"audio": audio, "duration_seconds": duration}, format="multipart")
        force_authenticate(request, self.user)
        return transcribe_view(request)

    def live_start(self):
        from graph.transcription_views import live_transcription_start
        request = self.factory.post("/api/audio/live/", {}, format="json")
        force_authenticate(request, self.user)
        return live_transcription_start(request)

    def live_end(self, session_id, user=None):
        from graph.transcription_views import live_transcription_end
        request = self.factory.post("/api/audio/live/end/", {"session_id": session_id}, format="json")
        force_authenticate(request, user or self.user)
        from jobs.services import database_context
        with database_context(user_id=(user or self.user).pk):
            return live_transcription_end(request)

    @override_settings(LIVE_TRANSCRIPTION_ENABLED=False)
    @patch("graph.transcription.requests.post")
    @override_settings(LIVE_TRANSCRIPTION_ENABLED=False)
    def test_live_can_be_switched_off(self, post):
        self.assertEqual(self.live_start().status_code, 404)
        post.assert_not_called()

    @override_settings(LIVE_TRANSCRIPTION_ENABLED=True, OPENAI_API_KEY="")
    @patch("graph.transcription.requests.post")
    def test_live_missing_key_records_failure(self, post):
        self.assertEqual(self.live_start().status_code, 503)
        self.assertEqual(AiUsageEvent.objects.get().status, "failed")
        post.assert_not_called()

    @override_settings(LIVE_TRANSCRIPTION_ENABLED=True, OPENAI_API_KEY="fake", OPENAI_LIVE_TRANSCRIBE_MODEL="gpt-live-transcribe")
    @patch("graph.transcription.requests.post")
    def test_live_mints_scoped_token_and_closes_owned_receipt(self, post):
        post.return_value.json.return_value = {"value": "ephemeral", "expires_at": 2000000000, "session": {"type": "transcription"}}
        response = self.live_start()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["token"], "ephemeral")
        self.assertNotIn("fake", str(response.data))
        self.assertTrue(post.call_args.args[0].endswith("/v1/realtime/client_secrets"))
        session = post.call_args.kwargs["json"]["session"]
        self.assertEqual((session["type"], session["audio"]["input"]["transcription"]["model"]), ("transcription", "gpt-live-transcribe"))
        self.assertNotIn("turn_detection", session["audio"]["input"])  # gpt-live-transcribe streams without it
        row = AiUsageEvent.objects.get()
        self.assertEqual(row.status, "usage_unconfirmed")
        self.assertIsNotNone(row.call_duration_ms)
        self.assertNotIn("ephemeral", str(row.metadata))
        other = get_user_model().objects.create_user(username="other@test.local", is_staff=True)
        self.assertEqual(self.live_end(response.data["session_id"], other).status_code, 404)
        self.assertEqual(self.live_end(response.data["session_id"]).status_code, 200)
        self.assertEqual(self.live_end(response.data["session_id"]).status_code, 200)
        row.refresh_from_db()
        self.assertEqual(row.usage_source, "server_timed")
        self.assertEqual(row.status, "usage_unconfirmed")
        self.assertTrue(row.metadata["server_ended"])

    def audio(self, mime="audio/wav", seconds=5):
        buffer = io.BytesIO()
        with wave.open(buffer, "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(8000)
            wav.writeframes(b"\0\0" * 8000 * seconds)
        return SimpleUploadedFile("voice.wav", buffer.getvalue(), content_type=mime)

    def test_rejects_invalid_upload_without_provider_request(self):
        response = self.post_audio(self.audio("text/plain"))
        self.assertEqual(response.status_code, 400)
        self.assertFalse(AiUsageEvent.objects.exists())

    @override_settings(OPENAI_API_KEY="")
    def test_missing_key_records_failure(self):
        response = self.post_audio(self.audio())
        self.assertEqual(response.status_code, 503)
        row = AiUsageEvent.objects.get()
        self.assertEqual(row.status, "failed")
        self.assertEqual(row.service, "transcription")

    @override_settings(OPENAI_API_KEY="test", OPENAI_TRANSCRIBE_MODEL="gpt-transcribe")
    @patch("graph.transcription.requests.post")
    def test_model_is_server_controlled_and_parsed_duration_unconfirmed(self, post):
        post.return_value.json.return_value = {"text": "سلام"}
        post.return_value.raise_for_status.return_value = None
        response = self.post_audio(self.audio())
        self.assertEqual(response.data["text"], "سلام")
        self.assertEqual(post.call_args.kwargs["data"]["model"], "gpt-transcribe")
        row = AiUsageEvent.objects.get()
        self.assertEqual(row.status, "usage_unconfirmed")
        self.assertEqual(row.usage_source, "server_parsed")
        self.assertEqual(row.duration_seconds, 5)

    def test_rejects_actual_duration_over_limit_even_when_client_reports_less(self):
        response = self.post_audio(self.audio(seconds=61), duration="1")
        self.assertEqual(response.status_code, 400)
        self.assertFalse(AiUsageEvent.objects.exists())

    @patch("graph.transcription.requests.post")
    def test_rejects_compressed_audio(self, post):
        response = self.post_audio(self.audio("audio/webm"))
        self.assertEqual(response.status_code, 400)
        post.assert_not_called()

    @override_settings(OPENAI_API_KEY="test")
    @patch("graph.transcription.requests.post", side_effect=requests.Timeout())
    def test_provider_failure_is_receipted_without_retry(self, post):
        response = self.post_audio(self.audio())
        self.assertEqual(response.status_code, 502)
        self.assertEqual(post.call_count, 1)
        self.assertEqual(AiUsageEvent.objects.get().status, "failed")
        self.assertIsNotNone(AiUsageEvent.objects.get().call_duration_ms)

    @override_settings(OPENAI_LIVE_TRANSCRIBE_MODEL="gpt-live-transcribe")
    def test_live_configuration_is_independent_and_disables_vad(self):
        from graph.transcription import live_transcription_config

        config = live_transcription_config()["audio"]["input"]
        self.assertEqual(config["transcription"], {"model": "gpt-live-transcribe", "language": "fa"})
        self.assertNotIn("turn_detection", config)
        self.assertEqual(config["format"], {"type": "audio/pcm", "rate": 24000})

    @override_settings(OPENAI_API_KEY="test", OPENAI_TRANSCRIBE_MODEL="gpt-transcribe")
    @patch("graph.transcription.requests.post")
    def test_provider_usage_and_model_are_recorded(self, post):
        post.return_value.json.return_value = {"text": "سلام", "model": "gpt-transcribe-actual", "usage": {"seconds": 4}}
        self.assertEqual(self.post_audio(self.audio()).status_code, 200)
        row = AiUsageEvent.objects.get()
        self.assertEqual(row.requested_model, "gpt-transcribe")
        self.assertEqual(row.model, "gpt-transcribe-actual")
        self.assertEqual(row.usage_source, "provider")
        self.assertEqual(row.duration_seconds, 4)

    @override_settings(OPENAI_API_KEY="test")
    @patch("graph.transcription.requests.post")
    def test_rewrites_wav_without_trailing_bytes(self, post):
        original = self.audio().read()
        upload = SimpleUploadedFile("audio.wav", original + b"extra", content_type="audio/wav")
        post.return_value.json.return_value = {"text": "سلام"}
        self.assertEqual(self.post_audio(upload).status_code, 200)
        self.assertEqual(post.call_args.kwargs["files"]["file"][1], original)
