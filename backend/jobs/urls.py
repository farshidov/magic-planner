from django.urls import path

from .views import proposal_job_view

urlpatterns = [path("proposals/<uuid:pk>/", proposal_job_view)]
