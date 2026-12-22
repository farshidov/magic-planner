from django.urls import path

from .views import features_view

urlpatterns = [path("features/", features_view)]
