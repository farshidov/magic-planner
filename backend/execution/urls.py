from django.urls import path

from .focus_block_views import execution_sessions_view
from .views import (
    checkins_view,
    decomposition_apply_view,
    decomposition_continue_view,
    decomposition_propose_view,
    decomposition_reject_view,
    decomposition_settings_view,
    decomposition_suggestion_view,
    estimation_calibration_view,
    undo_checkin_view,
)

urlpatterns = [
    path("calibration/", estimation_calibration_view),
    path("checkins/", checkins_view),
    path("checkins/<uuid:pk>/undo/", undo_checkin_view),
    path("sessions/", execution_sessions_view),
    path("decompositions/settings/", decomposition_settings_view),
    path("decompositions/suggestion/", decomposition_suggestion_view),
    path("decompositions/propose/", decomposition_propose_view),
    path("decompositions/continue/", decomposition_continue_view),
    path("decompositions/<uuid:pk>/apply/", decomposition_apply_view),
    path("decompositions/<uuid:pk>/reject/", decomposition_reject_view),
]
