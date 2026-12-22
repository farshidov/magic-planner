from django.urls import path

from .api import PersonalContextCollectionView, PersonalContextDetailView

urlpatterns = [
    path("", PersonalContextCollectionView.as_view(), name="personal-context"),
    path("<uuid:pk>/", PersonalContextDetailView.as_view(), name="personal-context-detail"),
]
