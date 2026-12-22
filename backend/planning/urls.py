from django.urls import path

from .commitment_views import (
    cancel_commitment_view,
    commitments_view,
    planning_today_view,
    reschedule_commitment_view,
    start_commitment_view,
)
from .views import primary_focus_view
from .review_views import weekly_review_view
from .ai_proposals import weekly_ai_proposal_view
from .scheduling_views import (
    confirm_schedule_proposal_view,
    create_schedule_proposal_view,
    schedule_proposal_view,
    scheduling_preferences_view,
)
from .advanced_views import (
    experiment_draft_view,
    experiment_evaluation_view,
    experiment_lifecycle_view,
    experiment_update_draft_view,
    experiments_view,
    weekly_adjustment_draft_view,
)

urlpatterns = [
    path("primary-focus/", primary_focus_view),
    path("today/", planning_today_view),
    path("commitments/", commitments_view),
    path("commitments/start/", start_commitment_view),
    path("commitments/<uuid:pk>/reschedule/", reschedule_commitment_view),
    path("commitments/<uuid:pk>/cancel/", cancel_commitment_view),
    path("weekly-review/", weekly_review_view),
    path("schedule/preferences/", scheduling_preferences_view),
    path("schedule/proposals/", create_schedule_proposal_view),
    path("schedule/proposals/<uuid:pk>/", schedule_proposal_view),
    path("schedule/proposals/<uuid:pk>/confirm/", confirm_schedule_proposal_view),
    path("weekly-adjustments/drafts/", weekly_adjustment_draft_view),
    path("weekly-adjustments/propose/", weekly_ai_proposal_view),
    path("experiments/", experiments_view),
    path("experiments/drafts/", experiment_draft_view),
    path("experiments/<uuid:pk>/draft/", experiment_update_draft_view),
    path("experiments/<uuid:pk>/lifecycle/", experiment_lifecycle_view),
    path("experiments/<uuid:pk>/evaluation/", experiment_evaluation_view),
]
