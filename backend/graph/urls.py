from django.urls import include, path
from rest_framework.routers import DefaultRouter

from . import views

router = DefaultRouter()
router.register("items", views.WorkItemViewSet, basename="items")

urlpatterns = [
    path("", include(router.urls)),
    path("today/", views.today_view),
    path("trash/", views.trash_view),
    path("trash/<uuid:batch_id>/restore/", views.trash_restore_view),
    path("packs/", views.packs_view),
    path("focus/", views.focus_view),
    path("capture/", views.capture_view),
    path("coach/", views.coach_view),
    path("drafts/<uuid:pk>/apply/", views.apply_draft_view),
    path("pins/", views.pins_view),
    path("reminders/", views.reminders_view),
    path("calendar/", views.calendar_view),
    path("stats/", views.stats_view),
    path("workspace/", views.workspace_view),
    path("catalog/", views.catalog_view),
    path("coach/session/", views.coach_session_view),
    path("coach/say/", views.coach_say_view),
    path("coach/realtime/", views.coach_realtime_view),
    path("coach/realtime/end/", views.coach_realtime_end_view),
    path("coach/realtime/ice/", views.coach_realtime_ice_view),
    path("coach/realtime/delegate/", views.coach_realtime_delegate_view),
    path("coach/realtime/delegate/confirm/", views.coach_realtime_delegate_confirm_view),
    path("coach/tool/", views.coach_tool_view),
    path("coach/prefs/", views.coach_prefs_view),
    path("coach/memory/", views.coach_memory_view),
    path("coach/memory/<uuid:pk>/", views.coach_memory_item_view),
    path("drafts/<uuid:pk>/reject/", views.reject_draft_view),
    path("hierarchy/propose-attach/", views.propose_attach_view),
    path("goal-breakdown/<uuid:item_id>/", views.goal_breakdown_view),
    path("items/<uuid:pk>/goal-suggestion/", views.goal_suggestion_view),
]
