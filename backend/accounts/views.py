from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.db.models import Sum
from django.shortcuts import get_object_or_404
from django.utils import timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from rest_framework import status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.tokens import RefreshToken

from billing.models import AiUsageEvent, Plan, UsageDay
from .models import AuthSession, EmailChallenge, Profile, hash_secret, normalize_code
from ai.quota import quota_state

from .permissions import AuthBurstThrottle, AuthDailyThrottle, IsStaffUser
from .serializers import (
    EmailChangeSerializer,
    EmailCodeSerializer,
    LogoutSerializer,
    MagicRequestSerializer,
    MagicVerifySerializer,
    PasswordChangeSerializer,
    PasswordLoginSerializer,
    PasswordResetSerializer,
    RefreshSerializer,
    RegisterSerializer,
)
from .services import (
    echo_payload,
    ensure_profile,
    ensure_subscription,
    ensure_workspace,
    get_or_create_email_user,
    issue_tokens,
    record_account_created,
    record_failed_login,
    revoke_all_sessions,
    revoke_session,
    email_challenges_enabled,
    send_challenge_email,
)
from .cookie_sessions import auth_token_response, rotate_refresh

User = get_user_model()


def _throttles():
    return [AuthBurstThrottle, AuthDailyThrottle]


def _find_challenge(identifier: str, kind: str, *, code: str = "", token: str = ""):
    ident = identifier.strip().lower()
    qs = EmailChallenge.objects.filter(identifier=ident, kind=kind, used_at__isnull=True)
    code = normalize_code(code)
    token = (token or "").strip()
    row = None
    if token:
        row = qs.filter(token_hash=hash_secret(token)).order_by("-created_at").first()
    if (row is None or not row.is_valid()) and code:
        row = qs.filter(code_hash=hash_secret(code)).order_by("-created_at").first()
    if row and row.is_valid():
        row.attempts += 1
        row.save(update_fields=["attempts"])
        return row
    latest = qs.order_by("-created_at").first()
    if latest:
        latest.attempts += 1
        latest.save(update_fields=["attempts"])
    return None


def _me_payload(user, request=None):
    profile = ensure_profile(user)
    workspace = ensure_workspace(user)
    sub = ensure_subscription(user)
    today = timezone.localdate()
    month_start = today.replace(day=1)
    usage = UsageDay.objects.filter(user=user, day__gte=month_start).aggregate(
        req=Sum("request_count"), ai=Sum("ai_count")
    )
    from billing.entitlements import effective_plan

    plan = effective_plan(user)
    return {
        "id": user.id,
        "email": user.email,
        "phone": profile.phone,
        "is_staff": user.is_staff or user.is_superuser,
        "email_verified": profile.email_verified,
        "has_password": user.has_usable_password(),
        "pending_email": profile.pending_email,
        "quiet_start": profile.quiet_start.strftime("%H:%M") if profile.quiet_start else "22:00",
        "quiet_end": profile.quiet_end.strftime("%H:%M") if profile.quiet_end else "08:00",
        "morning_start": profile.morning_start.strftime("%H:%M") if profile.morning_start else "07:30",
        "morning_end": profile.morning_end.strftime("%H:%M") if profile.morning_end else "09:00",
        "daily_push_enabled": profile.daily_push_enabled,
        "morning_digest_enabled": profile.morning_digest_enabled,
        "morning_digest_time": profile.morning_digest_time.strftime("%H:%M") if profile.morning_digest_time else "08:00",
        "night_summary_enabled": profile.night_summary_enabled,
        "night_summary_time": profile.night_summary_time.strftime("%H:%M") if profile.night_summary_time else "21:00",
        "snooze_default_minutes": profile.snooze_default_minutes,
        "timezone": profile.timezone,
        "workspace_id": str(workspace.id),
        "plan": {
            "slug": plan.slug if plan else "free",
            "name": plan.name if plan else "رایگان",
            "monthly_request_limit": plan.monthly_request_limit if plan else None,
            "monthly_ai_limit": plan.monthly_ai_limit if plan else None,
        },
        "usage_month": {
            "requests": usage["req"] or 0,
            "ai": usage["ai"] or 0,
        },
    }


class AuthCapabilitiesView(APIView):
    permission_classes = [AllowAny]

    def get(self, request):
        return Response({"password_signup_enabled": True, "email_challenges_enabled": email_challenges_enabled()})


class EmailChallengeView(APIView):
    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        if not email_challenges_enabled():
            from rest_framework.exceptions import APIException
            error = APIException({"detail": "ارسال ایمیل فعلاً غیرفعال است. با رمز وارد شوید.", "code": "email_unavailable"})
            error.status_code = 503
            raise error


class MagicRequestView(EmailChallengeView):
    permission_classes = [AllowAny]
    throttle_classes = _throttles()

    def post(self, request):
        ser = MagicRequestSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        ident = ser.validated_data["identifier"].strip().lower()
        method = ser.validated_data["method"]
        _, code, token = EmailChallenge.issue(ident, kind=EmailChallenge.KIND_MAGIC, method=method)
        if method == "email":
            send_challenge_email(EmailChallenge.KIND_MAGIC, ident, code, token)
        payload = {
            "ok": True,
            "message": "کد ورود ارسال شد.",
            "expires_minutes": 20,
        }
        payload.update(echo_payload(code, token))
        return Response(payload)


class MagicVerifyView(EmailChallengeView):
    permission_classes = [AllowAny]
    throttle_classes = _throttles()

    def post(self, request):
        ser = MagicVerifySerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        ident = ser.validated_data["identifier"].strip().lower()
        row = _find_challenge(
            ident,
            EmailChallenge.KIND_MAGIC,
            code=ser.validated_data.get("code") or "",
            token=ser.validated_data.get("token") or "",
        )
        if not row:
            return Response(
                {"detail": "کد یا پیوند نامعتبر است. دوباره درخواست کنید."},
                status=status.HTTP_401_UNAUTHORIZED,
            )
        row.mark_used()
        if row.method == "email":
            user = get_or_create_email_user(ident, request=request)
        else:
            username = f"phone:{ident}"[:150]
            user, created = User.objects.get_or_create(username=username, defaults={"email": ""})
            profile = ensure_profile(user)
            profile.phone = ident
            profile.save(update_fields=["phone"])
            workspace = ensure_workspace(user)
            ensure_subscription(user)
            if created:
                record_account_created(workspace, request=request)
        profile = ensure_profile(user)
        if not profile.email_verified_at:
            profile.email_verified_at = timezone.now()
            profile.save(update_fields=["email_verified_at"])
        return auth_token_response(request, issue_tokens(user, request))


class RegisterView(APIView):
    permission_classes = [AllowAny]
    throttle_classes = _throttles()

    def post(self, request):
        ser = RegisterSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        email = ser.validated_data["email"].strip().lower()
        duplicate = {"detail": "این ایمیل قبلاً ثبت شده است."}
        if User.objects.filter(email__iexact=email).exists():
            return Response(duplicate, status=status.HTTP_409_CONFLICT)
        try:
            with transaction.atomic():
                # username is unique, so concurrent registrations cannot claim an existing user.
                user = User.objects.create_user(username=email[:150], email=email, password=ser.validated_data["password"])
                ensure_profile(user)
                workspace = ensure_workspace(user)
                ensure_subscription(user)
                record_account_created(workspace, request=request)
        except IntegrityError:
            if User.objects.filter(username=email[:150]).exists():
                return Response(duplicate, status=status.HTTP_409_CONFLICT)
            raise
        if not email_challenges_enabled():
            payload = issue_tokens(user, request)
            payload["ok"] = True
            payload["message"] = "Account created."
            return auth_token_response(request, payload, status_code=status.HTTP_201_CREATED)
        _, code, token = EmailChallenge.issue(email, kind=EmailChallenge.KIND_VERIFY)
        send_challenge_email(EmailChallenge.KIND_VERIFY, email, code, token)
        payload = {"ok": True, "message": "Check your email for a verification code."}
        payload.update(echo_payload(code, token))
        return Response(payload, status=status.HTTP_201_CREATED)


class PasswordLoginView(APIView):
    permission_classes = [AllowAny]
    throttle_classes = _throttles()

    def post(self, request):
        ser = PasswordLoginSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        email = ser.validated_data["email"].strip().lower()
        user = User.objects.filter(email__iexact=email).first()
        if not user:
            return Response({"detail": "ایمیل یا رمز نادرست است."}, status=status.HTTP_401_UNAUTHORIZED)
        profile = ensure_profile(user)
        if profile.is_locked():
            return Response(
                {"detail": "حساب موقتاً قفل است. کمی بعد دوباره تلاش کنید.", "code": "locked"},
                status=status.HTTP_423_LOCKED,
            )
        if not user.has_usable_password() or not user.check_password(ser.validated_data["password"]):
            record_failed_login(profile)
            return Response({"detail": "ایمیل یا رمز نادرست است."}, status=status.HTTP_401_UNAUTHORIZED)
        if not user.is_active:
            return Response({"detail": "حساب غیرفعال است."}, status=status.HTTP_401_UNAUTHORIZED)
        if not profile.email_verified_at and email_challenges_enabled():
            return Response(
                {"detail": "ابتدا ایمیل را تأیید کنید.", "code": "email_not_verified"},
                status=status.HTTP_403_FORBIDDEN,
            )
        ensure_workspace(user)
        return auth_token_response(request, issue_tokens(user, request))


class VerifyEmailView(EmailChallengeView):
    permission_classes = [AllowAny]
    throttle_classes = _throttles()

    def post(self, request):
        ser = EmailCodeSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        email = ser.validated_data["email"].strip().lower()
        row = _find_challenge(
            email,
            EmailChallenge.KIND_VERIFY,
            code=ser.validated_data.get("code") or "",
            token=ser.validated_data.get("token") or "",
        )
        if not row:
            return Response({"detail": "کد تأیید نامعتبر است."}, status=status.HTTP_401_UNAUTHORIZED)
        row.mark_used()
        user = User.objects.filter(email__iexact=email).first()
        if not user:
            return Response({"detail": "حساب پیدا نشد."}, status=status.HTTP_404_NOT_FOUND)
        profile = ensure_profile(user)
        profile.email_verified_at = timezone.now()
        profile.save(update_fields=["email_verified_at"])
        ensure_workspace(user)
        ensure_subscription(user)
        return auth_token_response(request, issue_tokens(user, request))


class ResendVerificationView(EmailChallengeView):
    permission_classes = [AllowAny]
    throttle_classes = _throttles()

    def post(self, request):
        email = (request.data.get("email") or "").strip().lower()
        if not email:
            return Response({"detail": "ایمیل لازم است."}, status=400)
        user = User.objects.filter(email__iexact=email).first()
        payload = {"ok": True, "message": "If an account exists, we sent a code."}
        if user:
            profile = ensure_profile(user)
            if profile.email_verified_at:
                payload["already_verified"] = True
                payload["message"] = "Email already verified. Log in."
            else:
                _, code, token = EmailChallenge.issue(email, kind=EmailChallenge.KIND_VERIFY)
                send_challenge_email(EmailChallenge.KIND_VERIFY, email, code, token)
                payload.update(echo_payload(code, token))
        return Response(payload)


class PasswordForgotView(EmailChallengeView):
    permission_classes = [AllowAny]
    throttle_classes = _throttles()

    def post(self, request):
        email = (request.data.get("email") or "").strip().lower()
        payload = {"ok": True, "message": "اگر حساب وجود داشته باشد، کد بازنشانی ارسال شد."}
        user = User.objects.filter(email__iexact=email).first()
        if user:
            _, code, token = EmailChallenge.issue(email, kind=EmailChallenge.KIND_RESET)
            send_challenge_email(EmailChallenge.KIND_RESET, email, code, token)
            payload.update(echo_payload(code, token))
        return Response(payload)


class PasswordResetView(EmailChallengeView):
    permission_classes = [AllowAny]
    throttle_classes = _throttles()

    def post(self, request):
        ser = PasswordResetSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        email = ser.validated_data["email"].strip().lower()
        row = _find_challenge(
            email,
            EmailChallenge.KIND_RESET,
            code=ser.validated_data.get("code") or "",
            token=ser.validated_data.get("token") or "",
        )
        if not row:
            return Response({"detail": "کد بازنشانی نامعتبر است."}, status=status.HTTP_401_UNAUTHORIZED)
        user = User.objects.filter(email__iexact=email).first()
        if not user:
            return Response({"detail": "حساب پیدا نشد."}, status=status.HTTP_404_NOT_FOUND)
        row.mark_used()
        user.set_password(ser.validated_data["password"])
        user.save(update_fields=["password"])
        profile = ensure_profile(user)
        if not profile.email_verified_at:
            profile.email_verified_at = timezone.now()
            profile.save(update_fields=["email_verified_at"])
        revoke_all_sessions(user)
        return auth_token_response(request, issue_tokens(user, request))


class PasswordChangeView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        ser = PasswordChangeSerializer(data=request.data, context={"user": request.user})
        ser.is_valid(raise_exception=True)
        if request.user.has_usable_password() and not request.user.check_password(
            ser.validated_data.get("current_password") or ""
        ):
            return Response({"detail": "رمز فعلی نادرست است."}, status=400)
        request.user.set_password(ser.validated_data["password"])
        request.user.save(update_fields=["password"])
        revoke_all_sessions(request.user)
        return auth_token_response(request, issue_tokens(request.user, request))


class EmailChangeRequestView(EmailChallengeView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        ser = EmailChangeSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        if not request.user.check_password(ser.validated_data["password"]):
            return Response({"detail": "رمز نادرست است."}, status=400)
        new_email = ser.validated_data["email"].strip().lower()
        if User.objects.filter(email__iexact=new_email).exclude(pk=request.user.pk).exists():
            return Response({"detail": "این ایمیل در حساب دیگری است."}, status=409)
        profile = ensure_profile(request.user)
        profile.pending_email = new_email
        profile.save(update_fields=["pending_email"])
        _, code, token = EmailChallenge.issue(
            new_email, kind=EmailChallenge.KIND_CHANGE_EMAIL, extra=str(request.user.pk)
        )
        send_challenge_email(EmailChallenge.KIND_CHANGE_EMAIL, new_email, code, token)
        payload = {"ok": True, "message": "کد به ایمیل جدید ارسال شد."}
        payload.update(echo_payload(code, token))
        return Response(payload)


class EmailChangeConfirmView(EmailChallengeView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        ser = EmailCodeSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        email = ser.validated_data["email"].strip().lower()
        row = _find_challenge(
            email,
            EmailChallenge.KIND_CHANGE_EMAIL,
            code=ser.validated_data.get("code") or "",
            token=ser.validated_data.get("token") or "",
        )
        if not row or row.extra != str(request.user.pk):
            return Response({"detail": "کد نامعتبر است."}, status=401)
        if User.objects.filter(email__iexact=email).exclude(pk=request.user.pk).exists():
            return Response({"detail": "این ایمیل در حساب دیگری است."}, status=409)
        row.mark_used()
        request.user.email = email
        request.user.username = email[:150]
        request.user.save(update_fields=["email", "username"])
        profile = ensure_profile(request.user)
        profile.pending_email = ""
        profile.email_verified_at = timezone.now()
        profile.save(update_fields=["pending_email", "email_verified_at"])
        return Response(_me_payload(request.user, request))


class RefreshView(APIView):
    permission_classes = [AllowAny]
    throttle_classes = _throttles()

    def post(self, request):
        ser = RefreshSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        # Serialize rotation on the session row, as for cookie sessions. Two
        # parallel refreshes must never issue competing successors.
        payload, refresh = rotate_refresh(
            ser.validated_data["refresh"], request, retry_id=ser.validated_data.get("retry_id"),
        )
        if not payload:
            return Response({"detail": "نشست منقضی است. دوباره وارد شوید."}, status=401)
        return Response({**payload, "refresh": refresh}, headers={"Cache-Control": "no-store"})


class LogoutView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        ser = LogoutSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        raw = ser.validated_data.get("refresh") or ""
        if ser.validated_data.get("all"):
            revoke_all_sessions(request.user)
        elif raw:
            try:
                token = RefreshToken(raw)
                jti = str(token["jti"])
                session = AuthSession.objects.filter(user=request.user, jti=jti).first()
                if session:
                    revoke_session(session)
                else:
                    token.blacklist()
            except TokenError:
                pass
        return Response({"ok": True})


class SessionListView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        rows = AuthSession.objects.filter(user=request.user)[:20]
        return Response(
            {
                "sessions": [
                    {
                        "id": s.id,
                        "user_agent": s.user_agent,
                        "ip": s.ip,
                        "created_at": s.created_at.isoformat(),
                        "last_seen_at": s.last_seen_at.isoformat(),
                        "expires_at": s.expires_at.isoformat(),
                        "active": s.active,
                    }
                    for s in rows
                ]
            }
        )


class SessionRevokeView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, pk: int):
        session = AuthSession.objects.filter(user=request.user, pk=pk).first()
        if not session:
            return Response({"detail": "نشست پیدا نشد."}, status=404)
        revoke_session(session)
        return Response({"ok": True})


class MeView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        return Response(_me_payload(request.user, request))

    def patch(self, request):
        profile, _ = Profile.objects.get_or_create(user=request.user)
        from rest_framework import serializers
        from push_notifications.policy import validate_digest_time, validate_night_summary_time

        time_fields = {
            "quiet_start": serializers.TimeField(required=False),
            "quiet_end": serializers.TimeField(required=False),
            "morning_start": serializers.TimeField(required=False),
            "morning_end": serializers.TimeField(required=False),
            "morning_digest_time": serializers.TimeField(required=False),
            "night_summary_time": serializers.TimeField(required=False),
        }
        boolean_fields = {
            "morning_digest_enabled": serializers.BooleanField(required=False),
            "night_summary_enabled": serializers.BooleanField(required=False),
        }
        time_serializer = serializers.Serializer(data=request.data)
        time_serializer.fields.update(time_fields)
        time_serializer.fields.update(boolean_fields)
        if not time_serializer.is_valid():
            return Response(
                {"detail": "زمان واردشده معتبر نیست.", "code": "time_invalid", "errors": time_serializer.errors},
                status=status.HTTP_400_BAD_REQUEST,
            )
        requested_times = time_serializer.validated_data
        morning_start = requested_times.get("morning_start", profile.morning_start)
        morning_end = requested_times.get("morning_end", profile.morning_end)
        if morning_start >= morning_end:
            return Response(
                {"detail": "بازهٔ برنامه‌ریزی صبح باید در همان روز و با پایان دیرتر باشد.", "code": "morning_window_invalid"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        morning_digest_time = requested_times.get("morning_digest_time", profile.morning_digest_time)
        if "morning_digest_time" not in requested_times and not validate_digest_time(
            type("ProfilePolicy", (), {"morning_start": morning_start, "morning_end": morning_end})(),
            morning_digest_time,
        ):
            # Moving the morning window should not strand a previously valid
            # default; move the implicit digest to the new window start.
            morning_digest_time = morning_start
            requested_times["morning_digest_time"] = morning_digest_time
        if not validate_digest_time(
            type("ProfilePolicy", (), {"morning_start": morning_start, "morning_end": morning_end})(),
            morning_digest_time,
        ):
            return Response(
                {"detail": "زمان مرور صبح باید داخل پنجرهٔ صبح باشد.", "code": "morning_digest_time_invalid"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        night_summary_time = requested_times.get("night_summary_time", profile.night_summary_time)
        policy_profile = type(
            "ProfilePolicy",
            (),
            {
                "morning_start": morning_start,
                "morning_end": morning_end,
                "quiet_start": requested_times.get("quiet_start", profile.quiet_start),
                "quiet_end": requested_times.get("quiet_end", profile.quiet_end),
            },
        )()
        if not validate_night_summary_time(policy_profile, night_summary_time):
            return Response(
                {"detail": "زمان جمع‌بندی شب باید در عصر و بیرون از ساعات سکوت باشد.", "code": "night_summary_time_invalid"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        for field, value in requested_times.items():
            setattr(profile, field, value)
        if "snooze_default_minutes" in request.data:
            from push_notifications.actions import SNOOZE_MINUTES

            minutes = request.data["snooze_default_minutes"]
            if isinstance(minutes, bool) or minutes not in SNOOZE_MINUTES:
                return Response(
                    {"detail": "مدت تعویق معتبر نیست.", "code": "snooze_invalid"},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            profile.snooze_default_minutes = minutes
        if "timezone" in request.data:
            requested_timezone = request.data["timezone"]
            if not isinstance(requested_timezone, str):
                return Response(
                    {"detail": "منطقهٔ زمانی نامعتبر است.", "code": "timezone_invalid"},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            try:
                ZoneInfo(requested_timezone)
            except (ValueError, ZoneInfoNotFoundError):
                return Response(
                    {"detail": "منطقهٔ زمانی نامعتبر است.", "code": "timezone_invalid"},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            profile.timezone = requested_timezone
        profile.save()
        return self.get(request)


class StaffUsageView(APIView):
    permission_classes = [IsAuthenticated, IsStaffUser]

    def get(self, request):
        from django.db.models import Count, Q
        from graph.models import WorkItem

        today = timezone.localdate()
        month_start = today.replace(day=1)
        users = (
            User.objects.all()
            .select_related("subscription", "subscription__plan", "profile")
            .order_by("-date_joined")[:200]
        )
        item_counts = dict(
            WorkItem.objects.values("workspace__owner_id").annotate(n=Count("id")).values_list("workspace__owner_id", "n")
        )
        usage_map = {}
        for row in (
            UsageDay.objects.filter(day__gte=month_start)
            .values("user_id")
            .annotate(req=Sum("request_count"), ai=Sum("ai_count"))
        ):
            usage_map[row["user_id"]] = row
        ai_breakdown = list(
            AiUsageEvent.objects.filter(created_at__date__gte=month_start)
            .values("user_id", "provider", "service", "model")
            .annotate(
                **{f"{field}_unknown_requests": Count("id", filter=Q(**{f"{field}__isnull": True})) for field in (
                    "input_tokens", "output_tokens", "reasoning_tokens", "cached_input_tokens", "cache_write_tokens", "duration_seconds", "call_duration_ms", "cost_microusd")},
                requests=Count("id"),
                input_tokens=Sum("input_tokens"),
                output_tokens=Sum("output_tokens"),
                reasoning_tokens=Sum("reasoning_tokens"),
                cached_input_tokens=Sum("cached_input_tokens"),
                cache_write_tokens=Sum("cache_write_tokens"),
                duration_seconds=Sum("duration_seconds"),
                call_duration_ms=Sum("call_duration_ms"),
                unpriced_requests=Count("id", filter=Q(cost_microusd__isnull=True)),
                unconfirmed_requests=Count("id", filter=~Q(status="complete")),
                cost_microusd=Sum("cost_microusd"),
            )
            .order_by("user_id", "provider", "service", "model")
        )
        breakdown_by_user = {}
        for row in ai_breakdown:
            breakdown_by_user.setdefault(row["user_id"], []).append(row)
        out = []
        for u in users:
            sub = getattr(u, "subscription", None)
            usage = usage_map.get(u.id) or {}
            profile = getattr(u, "profile", None)
            out.append(
                {
                    "id": u.id,
                    "email": u.email,
                    "is_staff": u.is_staff,
                    "is_active": u.is_active,
                    "email_verified": bool(profile and profile.email_verified_at),
                    "date_joined": u.date_joined.isoformat(),
                    "last_login": u.last_login.isoformat() if u.last_login else None,
                    "plan": sub.plan.slug if sub else "free",
                    "items": item_counts.get(u.id, 0),
                    "requests_month": usage.get("req") or 0,
                    "ai_month": usage.get("ai") or 0,
                    "ai_breakdown_month": breakdown_by_user.get(u.id, []),
                }
            )
        plans = list(Plan.objects.order_by("sort_order").values("slug", "name", "is_active"))
        return Response({
            "users": out,
            "month_start": month_start.isoformat(),
            "plans": plans,
            "ai_breakdown_month": ai_breakdown,
            "ai_quota": quota_state(),
        })


class StaffUserPatchView(APIView):
    permission_classes = [IsAuthenticated, IsStaffUser]

    def patch(self, request, pk: int):
        user = get_object_or_404(User, pk=pk)
        if user.pk == request.user.pk and request.data.get("is_active") is False:
            return Response({"detail": "نمی‌توانید حساب خودتان را غیرفعال کنید."}, status=400)
        if "is_active" in request.data:
            user.is_active = bool(request.data["is_active"])
            user.save(update_fields=["is_active"])
            if not user.is_active:
                revoke_all_sessions(user)
        if "is_staff" in request.data and request.user.is_superuser:
            user.is_staff = bool(request.data["is_staff"])
            user.save(update_fields=["is_staff"])
        if request.data.get("plan"):
            plan = Plan.objects.filter(slug=request.data["plan"]).first()
            if not plan:
                return Response({"detail": "طرح پیدا نشد."}, status=400)
            sub = ensure_subscription(user)
            sub.plan = plan
            sub.save(update_fields=["plan"])
        return Response({"ok": True, "id": user.id, "is_active": user.is_active, "is_staff": user.is_staff})


class MyUsageView(APIView):
    """This month's AI use for the signed-in user: cost first, then tokens and live minutes."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        from datetime import datetime, timezone as dt_timezone

        from django.db.models import Count, Sum

        from billing.models import AiUsageEvent

        now = timezone.now()
        month_start = datetime(now.year, now.month, 1, tzinfo=dt_timezone.utc)
        resets_on = datetime(now.year + (now.month == 12), 1 if now.month == 12 else now.month + 1, 1, tzinfo=dt_timezone.utc)
        rows = (
            AiUsageEvent.objects.filter(user=request.user, created_at__gte=month_start)
            .values("service", "model")
            .annotate(
                calls=Count("id"), input_tokens=Sum("input_tokens"), output_tokens=Sum("output_tokens"),
                cached_input_tokens=Sum("cached_input_tokens"), reasoning_tokens=Sum("reasoning_tokens"),
                duration_seconds=Sum("duration_seconds"), cost_microusd=Sum("cost_microusd"),
            )
            .order_by("-cost_microusd")
        )
        models = []
        totals = {"cost_microusd": 0, "input_tokens": 0, "output_tokens": 0, "live_seconds": 0, "calls": 0}
        for row in rows:
            entry = {
                "service": row["service"], "model": row["model"], "calls": row["calls"],
                "input_tokens": row["input_tokens"] or 0, "output_tokens": row["output_tokens"] or 0,
                "cached_input_tokens": row["cached_input_tokens"] or 0, "reasoning_tokens": row["reasoning_tokens"] or 0,
                "duration_seconds": float(row["duration_seconds"] or 0), "cost_microusd": row["cost_microusd"] or 0,
            }
            models.append(entry)
            totals["cost_microusd"] += entry["cost_microusd"]
            totals["input_tokens"] += entry["input_tokens"]
            totals["output_tokens"] += entry["output_tokens"]
            totals["calls"] += entry["calls"]
            if entry["service"] in {"realtime", "transcription"}:
                totals["live_seconds"] += entry["duration_seconds"]
        return Response({
            "month_start": month_start.date().isoformat(),
            "resets_on": resets_on.date().isoformat(),
            "currency": "USD",
            "estimated": True,
            "totals": totals,
            "models": models,
        })
