import hashlib
import uuid
from datetime import date

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework import status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import Profile
from accounts.permissions import CanUsePlanner
from accounts.services import ensure_profile, ensure_workspace
from analytics.flags import is_feature_enabled
from analytics.models import ProductEvent

from .config import vapid_configuration_ready
from .models import DailyPushDelivery, ItemPushDelivery, ReleasePushDelivery, WebPushSubscription
from .serializers import PushSubscriptionSerializer
from .services import RELEASE_VERSION_PATTERN
from .summaries import build_summary


class PushSubscriptionView(APIView):
    permission_classes = [IsAuthenticated, CanUsePlanner]
    MAX_ACTIVE_DEVICES_PER_USER = 5

    def _context(self, request):
        profile = ensure_profile(request.user)
        workspace = ensure_workspace(request.user)
        push_feature = is_feature_enabled(workspace, "web_push")
        scheduled_feature = is_feature_enabled(workspace, "scheduled_item_push")
        device_id = request.query_params.get("device_id") or request.data.get("device_id")
        try:
            device_id = uuid.UUID(str(device_id)) if device_id else None
        except (ValueError, TypeError, AttributeError):
            device_id = None
        subscription = None
        if device_id:
            subscription = WebPushSubscription.objects.filter(user=request.user, device_id=device_id).first()
            app_version = request.headers.get("X-App-Version", "")
            if subscription and RELEASE_VERSION_PATTERN.fullmatch(app_version):
                WebPushSubscription.objects.filter(pk=subscription.pk).update(
                    last_seen_app_version=app_version,
                    last_seen_at=timezone.now(),
                )
                subscription.last_seen_app_version = app_version
        configured = vapid_configuration_ready()
        return profile, workspace, device_id, subscription, push_feature and configured, scheduled_feature

    def get(self, request):
        profile, workspace, device_id, subscription, available, scheduled_feature = self._context(request)
        latest_daily = None
        latest_item = None
        latest_release = None
        if subscription:
            latest_daily = DailyPushDelivery.objects.filter(subscription=subscription).order_by("-created_at").first()
            latest_item = ItemPushDelivery.objects.filter(subscription=subscription).order_by("-created_at").first()
            latest_release = ReleasePushDelivery.objects.filter(subscription=subscription).order_by("-created_at").first()

        def delivery_state(row, kind):
            if not row:
                return None
            return {
                "delivery_id": str(row.pk),
                "delivery_kind": kind,
                "status": row.status,
                "local_date": (
                    row.local_date.isoformat()
                    if hasattr(row, "local_date")
                    else row.source_local_date.isoformat()
                    if hasattr(row, "source_local_date")
                    else None
                ),
                "release_version": getattr(row, "release_version", None),
                "planned_for": row.planned_for.isoformat() if row.planned_for else None,
                "sent_at": row.sent_at.isoformat() if row.sent_at else None,
                "error_code": row.error_code or None,
            }

        candidates = [
            (latest_daily, latest_daily.delivery_kind if latest_daily else None),
            (latest_item, "item_reminder"),
            (latest_release, "release_update"),
        ]
        latest_row, latest_kind = max(
            ((row, kind) for row, kind in candidates if row is not None),
            key=lambda pair: pair[0].created_at,
            default=(None, None),
        )
        return Response({
            "available": available,
            "server_ready": available,
            "vapid_ready": vapid_configuration_ready(),
            "capabilities": {
                "morning_digest": available,
                "night_summary": available,
                "daily_digest": available,
                "scheduled_items": available and scheduled_feature,
                "release_updates": available and is_feature_enabled(workspace, "release_push"),
                "foreground_fallback": True,
            },
            "scheduled_item_push": bool(available and scheduled_feature),
            "subscribed": bool(subscription and subscription.enabled),
            "daily_enabled": bool(profile.daily_push_enabled),
            "morning_digest_enabled": bool(profile.morning_digest_enabled),
            "morning_digest_time": profile.morning_digest_time.strftime("%H:%M"),
            "night_summary_enabled": bool(profile.night_summary_enabled),
            "night_summary_time": profile.night_summary_time.strftime("%H:%M"),
            "release_push_enabled": bool(available and is_feature_enabled(workspace, "release_push")),
            "device_id": str(device_id) if device_id else None,
            "public_key": settings.WEB_PUSH_VAPID_PUBLIC_KEY if available else None,
            "minimum_attention_gap_minutes": settings.WEB_PUSH_MINIMUM_ATTENTION_GAP_MINUTES,
            "reason": None if available else "feature_or_server_configuration_unavailable",
            "last_delivery": delivery_state(latest_row, latest_kind),
        })

    def post(self, request):
        profile, workspace, _, _, available, _ = self._context(request)
        if not available:
            return Response({"detail": "اعلان زمان‌بندی‌شده در دسترس نیست.", "code": "push_unavailable"}, status=404)
        serializer = PushSubscriptionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        endpoint_hash = hashlib.sha256(data["endpoint"].encode()).hexdigest()
        app_version = request.headers.get("X-App-Version", "")
        if not RELEASE_VERSION_PATTERN.fullmatch(app_version):
            app_version = ""
        try:
            with transaction.atomic():
                row = WebPushSubscription.objects.select_for_update().filter(user=request.user, device_id=data["device_id"]).first()
                created = False
                if row is None:
                    if WebPushSubscription.objects.filter(user=request.user, enabled=True).count() >= self.MAX_ACTIVE_DEVICES_PER_USER:
                        return Response(
                            {"detail": "برای این حساب تعداد دستگاه‌های اعلان به سقف رسیده است.", "code": "push_device_limit"},
                            status=status.HTTP_429_TOO_MANY_REQUESTS,
                        )
                    row = WebPushSubscription.objects.create(
                        user=request.user,
                        endpoint=data["endpoint"],
                        endpoint_hash=endpoint_hash,
                        p256dh=data["p256dh"],
                        auth=data["auth"],
                        browser=data["browser"],
                        platform=data["platform"],
                        device_id=data["device_id"],
                        last_seen_app_version=app_version,
                        last_seen_at=timezone.now() if app_version else None,
                    )
                    created = True
                else:
                    if (
                        not row.enabled or row.revoked_at or row.endpoint_hash != endpoint_hash
                        or row.p256dh != data["p256dh"] or row.auth != data["auth"]
                    ):
                        row.registration_id = uuid.uuid4()
                    row.endpoint = data["endpoint"]
                    row.endpoint_hash = endpoint_hash
                    row.p256dh = data["p256dh"]
                    row.auth = data["auth"]
                    row.browser = data["browser"]
                    row.platform = data["platform"]
                    row.enabled = True
                    row.revoked_at = None
                    row.last_seen_app_version = app_version or row.last_seen_app_version
                    row.last_seen_at = timezone.now() if app_version else row.last_seen_at
                    row.save(update_fields=[
                        "endpoint", "endpoint_hash", "p256dh", "auth", "browser", "platform",
                        "enabled", "revoked_at", "registration_id", "last_seen_app_version", "last_seen_at", "updated_at",
                    ])
                profile.daily_push_enabled = True
                update_fields = ["daily_push_enabled"]
                if created and not profile.morning_digest_enabled:
                    profile.morning_digest_enabled = True
                    update_fields.append("morning_digest_enabled")
                profile.save(update_fields=update_fields)
        except IntegrityError:
            return Response(
                {"detail": "این دستگاه به حساب دیگری متصل است. ابتدا اعلان آن حساب را خاموش کنید.", "code": "push_device_bound"},
                status=status.HTTP_409_CONFLICT,
            )
        return Response({"subscribed": True, "daily_enabled": True, "device_id": str(row.device_id)}, status=201)

    @transaction.atomic
    def delete(self, request):
        profile, _, device_id, subscription, _, _ = self._context(request)
        if device_id is None:
            return Response({"detail": "شناسهٔ دستگاه معتبر نیست.", "code": "device_id_invalid"}, status=400)
        if subscription:
            subscription = WebPushSubscription.objects.select_for_update().get(pk=subscription.pk)
            subscription.enabled = False
            subscription.revoked_at = timezone.now()
            subscription.endpoint = ""
            subscription.endpoint_hash = hashlib.sha256(f"revoked:{uuid.uuid4()}".encode()).hexdigest()
            subscription.p256dh = ""
            subscription.auth = ""
            subscription.save(update_fields=[
                "enabled", "revoked_at", "endpoint", "endpoint_hash", "p256dh", "auth", "updated_at"
            ])
        if not WebPushSubscription.objects.filter(user=request.user, enabled=True).exists():
            profile.daily_push_enabled = False
            profile.save(update_fields=["daily_push_enabled"])
        return Response(status=204)


class NotificationSummaryView(APIView):
    permission_classes = [IsAuthenticated, CanUsePlanner]

    def get(self, request):
        kind = request.query_params.get("kind", DailyPushDelivery.KIND_MORNING_DIGEST)
        if kind not in {DailyPushDelivery.KIND_MORNING_DIGEST, DailyPushDelivery.KIND_NIGHT_SUMMARY}:
            return Response({"detail": "نوع مرور نامعتبر است."}, status=400)
        raw_date = request.query_params.get("date") or timezone.localdate().isoformat()
        try:
            local_day = date.fromisoformat(raw_date)
        except ValueError:
            return Response({"detail": "تاریخ نامعتبر است."}, status=400)
        profile = ensure_profile(request.user)
        workspace = ensure_workspace(request.user)
        payload = build_summary(workspace, profile, kind, local_day)
        return Response({
            "delivery_kind": kind,
            "local_date": local_day.isoformat(),
            "meaningful": payload is not None,
            "payload": payload,
        })


class PushEventView(APIView):
    permission_classes = [IsAuthenticated, CanUsePlanner]

    def post(self, request):
        if request.data.get("event") != "click":
            return Response({"detail": "رویداد اعلان نامعتبر است."}, status=400)
        raw_id = request.data.get("delivery_id")
        try:
            delivery_id = uuid.UUID(str(raw_id))
        except (ValueError, TypeError, AttributeError):
            return Response({"detail": "شناسهٔ اعلان نامعتبر است."}, status=400)
        kind = request.data.get("delivery_kind")
        if kind == "release_update":
            release_version = str(request.data.get("release_version") or "")
            if not RELEASE_VERSION_PATTERN.fullmatch(release_version):
                return Response({"detail": "نسخهٔ اعلان نامعتبر است."}, status=400)
            delivery = ReleasePushDelivery.objects.filter(
                pk=delivery_id,
                subscription__user=request.user,
                release_version=release_version,
            ).select_related("workspace").first()
            if delivery is None:
                return Response({"detail": "اعلان پیدا نشد."}, status=404)
            workspace = delivery.workspace
            event_key = f"push_opened:{delivery_id}:release_update:{release_version}"
            properties = {"delivery_kind": "release_update", "release_version": release_version}
        elif kind in {DailyPushDelivery.KIND_MORNING_DIGEST, DailyPushDelivery.KIND_NIGHT_SUMMARY, "item_reminder"}:
            try:
                local_day = date.fromisoformat(str(request.data.get("local_date")))
            except (ValueError, TypeError, AttributeError):
                return Response({"detail": "تاریخ اعلان نامعتبر است."}, status=400)
            if kind == "item_reminder":
                delivery = ItemPushDelivery.objects.filter(
                    pk=delivery_id,
                    subscription__user=request.user,
                    source_local_date=local_day,
                ).select_related("workspace").first()
            else:
                delivery = DailyPushDelivery.objects.filter(
                    pk=delivery_id,
                    subscription__user=request.user,
                    delivery_kind=kind,
                    local_date=local_day,
                ).select_related("workspace").first()
            if delivery is None:
                return Response({"detail": "اعلان پیدا نشد."}, status=404)
            workspace = delivery.workspace
            event_key = f"push_opened:{delivery_id}:{kind}:{local_day.isoformat()}"
            properties = {"delivery_kind": kind}
        else:
            return Response({"detail": "نوع اعلان نامعتبر است."}, status=400)
        ProductEvent.objects.get_or_create(
            workspace=workspace,
            event_key=event_key,
            defaults={
                "user": request.user,
                "event_name": "push_opened",
                "occurred_at": timezone.now(),
                "entity_type": "push_delivery",
                "entity_id": delivery_id,
                "properties": properties,
            },
        )
        return Response({"accepted": True}, status=202)


class PushItemActionView(APIView):
    """A reminder-notification button, sent by the service worker without a JWT.

    The signed token in the push payload is the only credential: it names one
    delivery row, allows done / dropped / snooze, and is spent on first use.
    """

    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "push_action"

    def post(self, request):
        from rest_framework import serializers

        from .actions import ACTIONS, ActionError, apply_item_action

        class Body(serializers.Serializer):
            token = serializers.CharField(max_length=512)
            action = serializers.ChoiceField(choices=ACTIONS)
            minutes = serializers.IntegerField(required=False, allow_null=True)

        body = Body(data=request.data)
        if not body.is_valid():
            return Response({"detail": "درخواست معتبر نیست.", "code": "invalid", "errors": body.errors}, status=status.HTTP_400_BAD_REQUEST)
        data = body.validated_data
        try:
            result = apply_item_action(data["token"], data["action"], data.get("minutes"))
        except ActionError as exc:
            return Response({"detail": exc.detail, "code": exc.code}, status=exc.status)
        return Response(result, headers={"Cache-Control": "no-store"})


class PushItemActionPreviewView(APIView):
    """The signed token's owner can preview the item behind the quick card."""

    permission_classes = [IsAuthenticated, CanUsePlanner]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "push_action"

    def post(self, request):
        from .actions import ActionError, preview_item_action

        token = request.data.get("token") if isinstance(request.data, dict) else None
        if not isinstance(token, str) or not token or len(token) > 512:
            return Response({"detail": "درخواست معتبر نیست.", "code": "invalid"}, status=status.HTTP_400_BAD_REQUEST)
        try:
            result = preview_item_action(token, request.user)
        except ActionError as exc:
            return Response({"detail": exc.detail, "code": exc.code}, status=exc.status)
        return Response(result, headers={"Cache-Control": "no-store"})


class PushTestView(APIView):
    """Send one real push to this device through the push service.

    The old test only drew a notification inside the page, which proves the permission but
    not that a reminder can travel server → Google/Apple → phone.
    """

    permission_classes = [IsAuthenticated, CanUsePlanner]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "push_test"

    def post(self, request):
        from .services import _disable_subscription, _send_subscription

        try:
            device_id = uuid.UUID(str(request.data.get("device_id")))
        except (ValueError, TypeError, AttributeError):
            return Response({"detail": "شناسهٔ دستگاه معتبر نیست.", "code": "device_id_invalid"}, status=400)
        subscription = WebPushSubscription.objects.filter(user=request.user, device_id=device_id, enabled=True).first()
        if subscription is None or not vapid_configuration_ready():
            return Response({"detail": "یادآوری روی این دستگاه روشن نیست.", "code": "not_subscribed"}, status=409)
        message = {
            "title": "یادآوری آزمایشی",
            "body": "این یادآوری از سرور آمد. یادآوری کارها هم همین‌طور می‌رسند.",
            "tag": "wg-server-test",
            "url": "/",
            "delivery_kind": "test",
        }
        accepted, provider_status = _send_subscription(subscription, message, ttl=300, urgency="high")
        now = timezone.now()
        if accepted:
            WebPushSubscription.objects.filter(pk=subscription.pk).update(last_success_at=now, updated_at=now)
            return Response({"accepted": True})
        if provider_status in {404, 410}:
            _disable_subscription(subscription, now)
            return Response({"accepted": False, "code": "subscription_expired",
                             "detail": "اشتراک این دستگاه منقضی شده بود. برنامه را دوباره باز کنید تا تازه شود."})
        return Response({"accepted": False, "code": "provider_unavailable",
                         "detail": "سرویس اعلان گوشی جواب نداد. کمی بعد دوباره امتحان کنید."})
