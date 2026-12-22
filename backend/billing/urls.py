from django.urls import path

from .views import BillingOverviewView, BillingPortalView, CheckoutView, StartTrialView, StripeWebhookView

urlpatterns = [
    path("", BillingOverviewView.as_view()),
    path("trial/start/", StartTrialView.as_view()),
    path("checkout/", CheckoutView.as_view()),
    path("portal/", BillingPortalView.as_view()),
    path("stripe/webhook/", StripeWebhookView.as_view()),
]
