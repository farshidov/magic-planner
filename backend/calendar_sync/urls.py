from django.urls import path

from . import views

urlpatterns = [
    path("connection/", views.connection_view),
    path("google/connect/", views.connect_google_view),
    path("google/callback/", views.google_callback_view),
    path("google/mirror/webhook/", views.google_calendar_mirror_webhook_view),
    path("google/disconnect/", views.disconnect_google_view),
    path("mirror/enable/", views.enable_calendar_mirroring_view),
    path("mirror/cases/<uuid:pk>/resolve/", views.resolve_calendar_reconciliation_case_view),
    path("calendars/select/", views.select_calendars_view),
    path("calendars/refresh/", views.refresh_calendars_view),
    path("calendars/sync/", views.sync_selected_view),
    path("availability/", views.availability_view),
]
