from rest_framework.permissions import BasePermission
from rest_framework.throttling import AnonRateThrottle, UserRateThrottle


class AuthBurstThrottle(AnonRateThrottle):
    scope = "auth_burst"


class AuthDailyThrottle(AnonRateThrottle):
    scope = "auth_daily"


class ApiUserThrottle(UserRateThrottle):
    scope = "api_user"


class IsEmailVerified(BasePermission):
    message = "ابتدا ایمیل را تأیید کنید."

    def has_permission(self, request, view):
        user = request.user
        if not user or not user.is_authenticated:
            return False
        if user.is_staff or user.is_superuser:
            return True
        from .models import Profile

        profile, _ = Profile.objects.get_or_create(user=user)
        return bool(profile.email_verified_at)


class CanUsePlanner(IsEmailVerified):
    """Allow password accounts to plan while email verification is unavailable."""

    def has_permission(self, request, view):
        from .services import email_challenges_enabled

        if not email_challenges_enabled() and request.user.is_authenticated and request.user.has_usable_password():
            return True
        return super().has_permission(request, view)


class IsStaffUser(BasePermission):
    def has_permission(self, request, view):
        user = request.user
        return bool(user and user.is_authenticated and (user.is_staff or user.is_superuser))
