from django.urls import path

from .transcription_views import live_transcription_end, live_transcription_start, live_transcription_status, transcribe_view

urlpatterns = [path("transcribe/", transcribe_view, name="audio-transcribe"),
               path("live/status/", live_transcription_status, name="audio-live-status"),
               path("live/", live_transcription_start, name="audio-live"),
               path("live/end/", live_transcription_end, name="audio-live-end")]
