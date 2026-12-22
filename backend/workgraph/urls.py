from django.contrib import admin
from django.conf import settings
from django.http import JsonResponse
from django.urls import include, path

from execution.focus_block_views import cancel_focus_block_view, focus_blocks_view
from push_notifications.services import current_release_version
from push_notifications.views import NotificationSummaryView


def health(_request):
    release_version = current_release_version()
    if not settings.DEBUG and not release_version:
        return JsonResponse({"ok": False, "service": "workgraph", "error": "release_version_missing"}, status=503)
    return JsonResponse({"ok": True, "service": "workgraph", "release_version": release_version or None})


urlpatterns = [
    path("admin/", admin.site.urls),
    path("api/health/", health),
    path("api/auth/", include("accounts.urls")),
    path("api/analytics/", include("analytics.urls")),
    path("api/push/", include("push_notifications.urls")),
    path("api/notifications/summary/", NotificationSummaryView.as_view()),
    path("api/billing/", include("billing.urls")),
    path("api/calendar/", include("calendar_sync.urls")),
    path("api/planning/", include("planning.urls")),
    path("api/execution/", include("execution.urls")),
    path("api/focus-blocks/", focus_blocks_view),
    path("api/focus-blocks/<uuid:pk>/cancel/", cancel_focus_block_view),
    path("api/jobs/", include("jobs.urls")),
    path("api/onboarding/", include("onboarding.urls")),
    path("api/personal-context/", include("personal_context.urls")),
    path("api/interviews/", include("interviews.urls")),
    path("api/automation/", include("automation.urls")),
    path("api/decisions/", include("semantic_judgments.urls")),
    path("api/audio/", include("graph.transcription_urls")),
    path("api/", include("graph.urls")),
]
