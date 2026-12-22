import io
import wave

import requests
from django.conf import settings


MAX_AUDIO_BYTES = 10 * 1024 * 1024
MAX_DURATION_SECONDS = 60
MIME_EXTENSIONS = {"audio/wav": "wav", "audio/x-wav": "wav"}


def audio_duration(audio, mime, reported):
    try:
        with wave.open(io.BytesIO(audio), "rb") as wav:
            rate, frames = wav.getframerate(), wav.getnframes()
            if wav.getnchannels() != 1 or wav.getsampwidth() != 2 or not 8000 <= rate <= 48000 or not 0 < frames <= rate * MAX_DURATION_SECONDS:
                raise ValueError("فایل باید صدای تک‌کاناله و حداکثر ۶۰ ثانیه باشد.")
            samples = wav.readframes(frames)
            if len(samples) != frames * 2:
                raise ValueError("فایل صوتی ناقص است.")
        output = io.BytesIO()
        with wave.open(output, "wb") as canonical:
            canonical.setnchannels(1)
            canonical.setsampwidth(2)
            canonical.setframerate(rate)
            canonical.writeframes(samples)
        return frames / rate, "server_parsed", output.getvalue()
    except (wave.Error, EOFError, ZeroDivisionError):
        raise ValueError("فایل صوتی معتبر نیست.")


def transcribe_audio(audio, mime):
    model = getattr(settings, "OPENAI_TRANSCRIBE_MODEL", "") or "gpt-transcribe"
    response = requests.post(
        "https://api.openai.com/v1/audio/transcriptions",
        headers={"Authorization": f"Bearer {settings.OPENAI_API_KEY}"},
        files={"file": (f"recording.{MIME_EXTENSIONS[mime]}", audio, mime)},
        data={"model": model}, timeout=30,
    )
    response.raise_for_status()
    result = response.json()
    if not isinstance(result, dict) or not isinstance(result.get("text"), str):
        raise ValueError("Invalid provider response")
    return result


def live_transcription_config():
    """Streaming dictation: gpt-live-transcribe emits word-by-word deltas while audio arrives (no turn detection)."""
    return {"type": "transcription", "audio": {"input": {
        "format": {"type": "audio/pcm", "rate": 24000},
        "transcription": {"model": getattr(settings, "OPENAI_LIVE_TRANSCRIBE_MODEL", "") or "gpt-live-transcribe", "language": "fa"},
    }}}


def mint_live_transcription():
    """Short-lived browser credential for a transcription-only Realtime session (POST /v1/realtime/client_secrets)."""
    response = requests.post(
        "https://api.openai.com/v1/realtime/client_secrets",
        headers={"Authorization": f"Bearer {settings.OPENAI_API_KEY}"},
        json={"session": live_transcription_config()},
        timeout=30,
    )
    response.raise_for_status()
    result = response.json()
    if not isinstance(result, dict) or not isinstance(result.get("value"), str) or not result["value"]:
        raise ValueError("Invalid transcription credential")
    return {"value": result["value"], "expires_at": result.get("expires_at") or 0}
