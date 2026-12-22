from __future__ import annotations

from django.conf import settings
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_exempt
from rest_framework import serializers
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.permissions import IsEmailVerified
from accounts.rls import system_rls
from accounts.services import ensure_subscription
from graph.tenant import resolve_request_workspace

from .checkout import begin_checkout
from .services import billing_overview, start_pro_trial
from .stripe_provider import BillingProviderError, create_portal_session
from .stripe_webhooks import decode_stripe_event, process_stripe_event, verify_stripe_signature


class CheckoutSerializer(serializers.Serializer):
    interval = serializers.ChoiceField(choices=["monthly", "annual"])
    idempotency_key = serializers.RegexField(r"^[A-Za-z0-9_-]{8,80}$")


class BillingOverviewView(APIView):
    permission_classes = [IsAuthenticated, IsEmailVerified]

    def get(self, request):
        workspace = resolve_request_workspace(request.user)
        return Response(billing_overview(request.user, workspace))


class StartTrialView(APIView):
    permission_classes = [IsAuthenticated, IsEmailVerified]

    def post(self, request):
        workspace = resolve_request_workspace(request.user)
        ensure_subscription(request.user)
        try:
            subscription, replay = start_pro_trial(request.user, workspace)
        except ValueError as exc:
            code = str(exc)
            messages = {
                "trial_already_used": "دورهٔ آزمایشی قبلاً استفاده شده است.",
                "trial_not_eligible": "برای شروع دورهٔ آزمایشی هنوز شرایط لازم فراهم نیست.",
                "trial_unavailable": "دورهٔ آزمایشی اکنون در دسترس نیست.",
            }
            return Response({"detail": messages.get(code, "درخواست دورهٔ آزمایشی پذیرفته نشد."), "code": code}, status=409)
        return Response({
            "ok": True,
            "already_started": replay,
            "trial_started_at": subscription.trial_started_at.isoformat(),
            "trial_ends_at": subscription.trial_ends_at.isoformat(),
        })


class CheckoutView(APIView):
    permission_classes = [IsAuthenticated, IsEmailVerified]

    def post(self, request):
        serializer = CheckoutSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        workspace = resolve_request_workspace(request.user)
        overview = billing_overview(request.user, workspace)
        interval = serializer.validated_data["interval"]
        try:
            url, kind = begin_checkout(
                request.user, ensure_subscription(request.user), interval,
                available=overview["checkout"][f"{interval}_available"],
            )
        except BillingProviderError as exc:
            messages = {
                "billing_unavailable": "پرداخت هنوز برای این طرح فعال نشده است.",
                "billing_checkout_pending": "درخواست پرداخت قبلی هنوز در حال بررسی است. کمی بعد دوباره تلاش کنید.",
            }
            return Response({
                "detail": messages.get(exc.code, "درخواست پرداخت انجام نشد. کمی بعد دوباره تلاش کنید."),
                "code": exc.code,
            }, status=exc.status_code)
        return Response({"url": url, "kind": kind})


class BillingPortalView(APIView):
    permission_classes = [IsAuthenticated, IsEmailVerified]

    def post(self, request):
        workspace = resolve_request_workspace(request.user)
        overview = billing_overview(request.user, workspace)
        if not overview["portal_available"]:
            return Response({"detail": "مدیریت پرداخت برای این حساب در دسترس نیست.", "code": "billing_portal_unavailable"}, status=409)
        from .models import Subscription

        subscription = Subscription.objects.get(user=request.user)
        try:
            url = create_portal_session(customer_id=subscription.provider_customer_id or subscription.stripe_customer_id)
        except BillingProviderError as exc:
            return Response({"detail": "مدیریت پرداخت باز نشد. کمی بعد دوباره تلاش کنید.", "code": exc.code}, status=exc.status_code)
        return Response({"url": url})


@method_decorator(csrf_exempt, name="dispatch")
class StripeWebhookView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request):
        if not settings.BILLING_LIVE_ENABLED or not settings.BILLING_ENFORCE_ENTITLEMENTS or not settings.BILLING_STRIPE_WEBHOOK_SECRET:
            return Response({"detail": "پردازش صورتحساب فعال نیست."}, status=503)
        raw = request.body
        if len(raw) > 256 * 1024:
            return Response({"detail": "رویداد صورتحساب بیش از حد بزرگ است."}, status=413)
        if not verify_stripe_signature(raw, request.headers.get("Stripe-Signature", "")):
            return Response({"detail": "امضای رویداد معتبر نیست."}, status=400)
        try:
            event = decode_stripe_event(raw)
            # Signed by Stripe, not by a user: write as the system RLS context.
            with system_rls():
                outcome, _created = process_stripe_event(event)
        except ValueError:
            return Response({"detail": "ساختار رویداد صورتحساب معتبر نیست."}, status=400)
        return Response({"received": True, "outcome": outcome})
