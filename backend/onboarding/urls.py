from django.urls import path

from . import views

urlpatterns = [
    path("", views.state_view),
    path("focus/", views.focus_view),
    path("brain-dump/", views.brain_dump_view),
    path("proposal/", views.proposal_view),
    path("proposal/manual/", views.manual_proposal_view),
    path("proposal/reject/", views.reject_proposal_view),
    path("first-must-win-visible/", views.first_must_win_visible_view),
    path("complete/", views.complete_view),
    path("skip/", views.skip_view),
]
