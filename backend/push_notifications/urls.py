from django.urls import path

from .views import PushEventView, PushItemActionPreviewView, PushItemActionView, PushSubscriptionView, PushTestView

urlpatterns = [
    path("subscription/", PushSubscriptionView.as_view()),
    path("events/", PushEventView.as_view()),
    path("act/", PushItemActionView.as_view()),
    path("act/preview/", PushItemActionPreviewView.as_view()),
    path("test/", PushTestView.as_view()),
]

