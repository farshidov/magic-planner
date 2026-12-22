from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as DjangoUserAdmin
from django.contrib.auth.models import User

from .models import AuthSession, EmailChallenge, Profile


class ProfileInline(admin.StackedInline):
    model = Profile
    extra = 0


class AuthSessionInline(admin.TabularInline):
    model = AuthSession
    extra = 0
    readonly_fields = ("jti", "user_agent", "ip", "created_at", "last_seen_at", "expires_at", "revoked_at")
    can_delete = False


class UserAdmin(DjangoUserAdmin):
    inlines = [ProfileInline, AuthSessionInline]
    list_display = ("id", "email", "is_active", "is_staff", "email_verified", "last_login", "date_joined")
    list_filter = ("is_staff", "is_active", "is_superuser")
    search_fields = ("email", "username")
    ordering = ("-date_joined",)

    def get_queryset(self, request):
        return super().get_queryset(request).select_related("profile")

    @admin.display(boolean=True, description="ایمیل تأیید")
    def email_verified(self, obj):
        profile = getattr(obj, "profile", None)
        return bool(profile and profile.email_verified_at)


@admin.register(Profile)
class ProfileAdmin(admin.ModelAdmin):
    list_display = ("user", "email_verified_at", "failed_logins", "locked_until", "last_login_ip")
    search_fields = ("user__email",)


@admin.register(EmailChallenge)
class EmailChallengeAdmin(admin.ModelAdmin):
    list_display = ("identifier", "kind", "method", "expires_at", "used_at", "attempts", "created_at")
    list_filter = ("kind", "method")
    search_fields = ("identifier",)
    readonly_fields = ("token_hash", "code_hash")


@admin.register(AuthSession)
class AuthSessionAdmin(admin.ModelAdmin):
    list_display = ("user", "ip", "created_at", "last_seen_at", "revoked_at")
    list_filter = ("revoked_at",)
    search_fields = ("user__email", "ip", "user_agent")
    readonly_fields = ("jti",)


admin.site.unregister(User)
admin.site.register(User, UserAdmin)
admin.site.site_header = "Magic Planner"
admin.site.site_title = "Magic Planner"
admin.site.index_title = "Users, sessions, and API usage"
