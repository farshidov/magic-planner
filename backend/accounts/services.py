from __future__ import annotations

import ipaddress

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.mail import send_mail
from django.db import connection, transaction
from django.utils import timezone
from rest_framework_simplejwt.token_blacklist.models import BlacklistedToken, OutstandingToken
from rest_framework_simplejwt.tokens import RefreshToken

from .models import AuthSession, EmailChallenge, Profile

User = get_user_model()


def _valid_ip(raw: str | None) -> str | None:
    text = (raw or "").strip().split(",")[0].strip()
    if not text or "{" in text:
        return None
    if "%" in text:
        text = text.split("%", 1)[0]
    text = text[:45]
    try:
        return str(ipaddress.ip_address(text))
    except ValueError:
        return None


def client_ip(request) -> str | None:
    """Best-effort client IP. Ignore unexpanded proxy placeholders like {remote_ip}."""
    return (
        _valid_ip(request.META.get("HTTP_CF_CONNECTING_IP"))
        or _valid_ip(request.META.get("HTTP_X_FORWARDED_FOR"))
        or _valid_ip(request.META.get("HTTP_X_REAL_IP"))
        or _valid_ip(request.META.get("REMOTE_ADDR"))
    )


def public_base() -> str:
    return (getattr(settings, "PUBLIC_BASE_URL", "") or "http://localhost:3000").rstrip("/")


def send_auth_email(to: str, subject: str, body: str) -> None:
    if not to or "@" not in to:
        return
    send_mail(
        subject=subject,
        message=body,
        from_email=settings.DEFAULT_FROM_EMAIL,
        recipient_list=[to],
        fail_silently=True,
    )


def echo_payload(code: str, token: str) -> dict:
    if settings.DEBUG and settings.ECHO_MAGIC_CODES:
        return {"dev_code": code, "dev_token": token}
    return {}


def email_challenges_enabled() -> bool:
    if settings.DEBUG and settings.ECHO_MAGIC_CODES:
        return True
    return settings.EMAIL_CHALLENGES_ENABLED and settings.EMAIL_BACKEND not in {
        "django.core.mail.backends.console.EmailBackend",
        "django.core.mail.backends.filebased.EmailBackend",
        "django.core.mail.backends.dummy.EmailBackend",
    }


def ensure_profile(user) -> Profile:
    profile, _ = Profile.objects.get_or_create(user=user)
    return profile


def ensure_workspace(user):
    from graph.models import PackInstall, Workspace
    from graph.packs import install_pack

    # Registration and magic-link verification reach this helper before the
    # request has an authenticated tenant. Temporarily bind the new owner's id
    # for this transaction so FORCE RLS can authorize only their own workspace.
    with transaction.atomic():
        previous_user = previous_staff = None
        if connection.vendor == "postgresql":
            with connection.cursor() as cursor:
                cursor.execute("SELECT current_setting('app.user_id', true), current_setting('app.is_staff', true)")
                previous_user, previous_staff = cursor.fetchone()
                cursor.execute("SELECT set_config('app.user_id', %s, true)", [str(user.pk)])
                cursor.execute("SELECT set_config('app.is_staff', '0', true)")
        try:
            ws, _ = Workspace.objects.get_or_create(owner=user, defaults={"name": "فضای شخصی"})
            # Finish first-touch graph setup before issuing credentials. Otherwise
            # the PWA's parallel startup reads can race to install the same pack.
            if not ws.pack_installs.filter(pack=PackInstall.PACK_OKR).exists():
                install_pack(ws, PackInstall.PACK_OKR)
            return ws
        finally:
            if connection.vendor == "postgresql":
                with connection.cursor() as cursor:
                    cursor.execute("SELECT set_config('app.user_id', %s, true)", [previous_user or ""])
                    cursor.execute("SELECT set_config('app.is_staff', %s, true)", [previous_staff or "0"])


def ensure_subscription(user):
    from billing.models import Plan, Subscription

    plan = Plan.objects.filter(slug="free", is_active=True).first() or Plan.objects.filter(is_active=True).first()
    if not plan:
        plan = Plan.objects.create(
            slug="free",
            name="رایگان",
            monthly_request_limit=10_000,
            monthly_ai_limit=200,
        )
    sub, _ = Subscription.objects.get_or_create(
        user=user, defaults={"plan": plan, "status": Subscription.STATUS_ACTIVE}
    )
    return sub


def record_account_created(workspace, request=None):
    """Record the cohort denominator without storing the account identifier as content."""
    from analytics.events import record_product_event

    record_product_event(
        workspace,
        "account_created",
        event_key=f"account_created:{workspace.pk}",
        entity_type="account",
        request=request,
    )


def get_or_create_email_user(email: str, request=None) -> User:
    ident = email.strip().lower()
    user = User.objects.filter(email__iexact=ident).first()
    if user:
        ensure_profile(user)
        ensure_workspace(user)
        ensure_subscription(user)
        return user
    username = ident[:150]
    if User.objects.filter(username=username).exists():
        username = f"u{User.objects.count()}_{username[:120]}"
    user = User.objects.create_user(username=username, email=ident)
    ensure_profile(user)
    workspace = ensure_workspace(user)
    ensure_subscription(user)
    record_account_created(workspace, request=request)
    return user


def issue_tokens(user, request) -> dict:
    refresh = RefreshToken.for_user(user)
    lifetime = refresh.access_token.lifetime
    session = AuthSession.objects.create(
        user=user,
        jti=str(refresh["jti"]),
        user_agent=(request.META.get("HTTP_USER_AGENT") or "")[:300],
        ip=client_ip(request),
        expires_at=timezone.now() + refresh.lifetime,
    )
    profile = ensure_profile(user)
    profile.last_login_ip = client_ip(request)
    profile.failed_logins = 0
    profile.locked_until = None
    profile.save(update_fields=["last_login_ip", "failed_logins", "locked_until"])
    user.last_login = timezone.now()
    user.save(update_fields=["last_login"])
    return {
        "access": str(refresh.access_token),
        "refresh": str(refresh),
        "session_id": session.id,
        "access_expires_in": int(lifetime.total_seconds()),
    }


def revoke_session(session: AuthSession) -> None:
    if session.revoked_at:
        return
    session.revoked_at = timezone.now()
    session.save(update_fields=["revoked_at"])
    for token in OutstandingToken.objects.filter(jti=session.jti):
        BlacklistedToken.objects.get_or_create(token=token)


def revoke_all_sessions(user) -> int:
    n = 0
    for session in AuthSession.objects.filter(user=user, revoked_at__isnull=True):
        revoke_session(session)
        n += 1
    return n


def record_failed_login(profile: Profile) -> None:
    profile.failed_logins = (profile.failed_logins or 0) + 1
    limit = getattr(settings, "AUTH_LOCK_AFTER", 5)
    minutes = getattr(settings, "AUTH_LOCK_MINUTES", 15)
    if profile.failed_logins >= limit:
        from datetime import timedelta

        profile.locked_until = timezone.now() + timedelta(minutes=minutes)
    profile.save(update_fields=["failed_logins", "locked_until"])


def send_challenge_email(kind: str, email: str, code: str, token: str) -> None:
    base = public_base()
    if kind == EmailChallenge.KIND_MAGIC:
        send_auth_email(
            email,
            "Magic Planner sign-in code",
            f"Your code: {code}\n\nOr open:\n{base}/?auth=magic&identifier={email}&token={token}\n\nValid for 20 minutes.",
        )
    elif kind == EmailChallenge.KIND_VERIFY:
        send_auth_email(
            email,
            "Verify your Magic Planner email",
            f"Your verification code: {code}\n\n{base}/?auth=verify&identifier={email}&token={token}",
        )
    elif kind == EmailChallenge.KIND_RESET:
        send_auth_email(
            email,
            "Reset your Magic Planner password",
            f"Your reset code: {code}\n\n{base}/?auth=reset&identifier={email}&token={token}",
        )
    elif kind == EmailChallenge.KIND_CHANGE_EMAIL:
        send_auth_email(
            email,
            "Confirm your new Magic Planner email",
            f"Your confirmation code: {code}\n\n{base}/?auth=change-email&identifier={email}&token={token}",
        )
