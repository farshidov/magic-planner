from django.urls import path

from . import views

urlpatterns = [
    path("catalog/", views.catalog, name="decision-catalog"),
    path("attempts/", views.attempts, name="decision-attempts"),
    path("signals/", views.signals, name="decision-signals"),
    path("calibration/", views.calibration, name="decision-calibration"),
    path("notification-report/", views.notification_report, name="decision-notification-report"),
]
