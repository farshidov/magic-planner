import hashlib
import secrets
import uuid
from datetime import time, timedelta

from django.conf import settings
from django.db import models
from django.utils import timezone


def hash_secret(raw: str) -> str:
    return hashlib.sha256(f"{settings.SECRET_KEY}:{raw}".encode()).hexdigest()


_DIGIT_MAP = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")


def normalize_code(raw: str) -> str:
    return (raw or "").translate(_DIGIT_MAP).strip()


def random_code() -> str:
    return f"{secrets.randbelow(1_000_000):06d}"


def random_token() -> str:
    return secrets.token_urlsafe(32)


class Profile(models.Model):
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="profile"
    )
    phone = models.CharField(max_length=32, blank=True, default="")
    quiet_start = models.TimeField(default=time(22, 0))
    quiet_end = models.TimeField(default=time(8, 0))
    morning_start = models.TimeField(default=time(7, 30))
    morning_end = models.TimeField(default=time(9, 0))
    daily_push_enabled = models.BooleanField(default=False)
    morning_digest_enabled = models.BooleanField(default=True)
    morning_digest_time = models.TimeField(default=time(8, 0))
    night_summary_enabled = models.BooleanField(default=True)
    night_summary_time = models.TimeField(default=time(21, 0))
    # Minutes the «… بعد» button on a reminder notification snoozes for.
    snooze_default_minutes = models.PositiveSmallIntegerField(default=15)
    timezone = models.CharField(max_length=64, default="Asia/Tehran")
    email_verified_at = models.DateTimeField(null=True, blank=True)
    pending_email = models.EmailField(blank=True, default="")
    failed_logins = models.PositiveSmallIntegerField(default=0)
    locked_until = models.DateTimeField(null=True, blank=True)
    last_login_ip = models.GenericIPAddressField(null=True, blank=True)

    def __str__(self) -> str:
        return self.user.username

    @property
    def email_verified(self) -> bool:
        return self.email_verified_at is not None

    def is_locked(self) -> bool:
        return bool(self.locked_until and self.locked_until > timezone.now())


class EmailChallenge(models.Model):
    KIND_MAGIC = "magic"
    KIND_VERIFY = "verify"
    KIND_RESET = "reset"
    KIND_CHANGE_EMAIL = "change_email"
    KIND_CHOICES = [
        (KIND_MAGIC, "ورود با کد"),
        (KIND_VERIFY, "تأیید ایمیل"),
        (KIND_RESET, "بازنشانی رمز"),
        (KIND_CHANGE_EMAIL, "تغییر ایمیل"),
    ]

    identifier = models.CharField(max_length=255, db_index=True)
    method = models.CharField(max_length=16, default="email")
    kind = models.CharField(max_length=16, choices=KIND_CHOICES, default=KIND_MAGIC)
    token_hash = models.CharField(max_length=64, unique=True)
    code_hash = models.CharField(max_length=64)
    extra = models.CharField(max_length=255, blank=True, default="")
    expires_at = models.DateTimeField()
    used_at = models.DateTimeField(null=True, blank=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [models.Index(fields=["identifier", "kind", "-created_at"])]

    @classmethod
    def issue(cls, identifier: str, *, kind: str, method: str = "email", extra: str = "") -> tuple["EmailChallenge", str, str]:
        ident = identifier.strip().lower()
        cls.objects.filter(identifier=ident, kind=kind, used_at__isnull=True).update(used_at=timezone.now())
        ttl = timedelta(minutes=getattr(settings, "MAGIC_LINK_TTL_MINUTES", 20))
        code = random_code()
        token = random_token()
        row = cls.objects.create(
            identifier=ident,
            method=method,
            kind=kind,
            token_hash=hash_secret(token),
            code_hash=hash_secret(code),
            extra=extra,
            expires_at=timezone.now() + ttl,
        )
        return row, code, token

    def is_valid(self) -> bool:
        return self.used_at is None and timezone.now() < self.expires_at and self.attempts < 8

    def check_code(self, code: str) -> bool:
        self.attempts += 1
        self.save(update_fields=["attempts"])
        return self.is_valid() and secrets.compare_digest(self.code_hash, hash_secret(code.strip()))

    def check_token(self, token: str) -> bool:
        self.attempts += 1
        self.save(update_fields=["attempts"])
        return self.is_valid() and secrets.compare_digest(self.token_hash, hash_secret(token.strip()))

    def mark_used(self) -> None:
        self.used_at = timezone.now()
        self.save(update_fields=["used_at"])


class AuthSession(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="auth_sessions"
    )
    jti = models.CharField(max_length=64, unique=True, db_index=True)
    user_agent = models.CharField(max_length=300, blank=True, default="")
    ip = models.GenericIPAddressField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    last_seen_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    revoked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-last_seen_at"]

    @property
    def active(self) -> bool:
        return self.revoked_at is None and self.expires_at > timezone.now()


class AccountDeletionRequest(models.Model):
    STATUS_SCHEDULED = "scheduled"
    STATUS_BLOCKED = "blocked"
    STATUS_PROCESSING = "processing"
    STATUS_CANCELLED = "cancelled"
    STATUS_COMPLETED = "completed"
    STATUS_CHOICES = [
        (STATUS_SCHEDULED, "Scheduled"),
        (STATUS_BLOCKED, "Blocked by a safety check"),
        (STATUS_PROCESSING, "Processing"),
        (STATUS_CANCELLED, "Cancelled"),
        (STATUS_COMPLETED, "Completed"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="account_deletion_requests",
    )
    # Deliberately not a foreign key: the minimum audit row survives user deletion,
    # and the identifier is cleared when cleanup completes.
    workspace_id_snapshot = models.UUIDField(null=True, blank=True)
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=STATUS_SCHEDULED)
    blocker_code = models.CharField(max_length=48, blank=True, default="")
    requested_at = models.DateTimeField(default=timezone.now)
    scheduled_for = models.DateTimeField(db_index=True)
    processing_started_at = models.DateTimeField(null=True, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user"],
                condition=models.Q(status__in=["scheduled", "blocked", "processing"]),
                name="accounts_one_active_deletion_request",
            ),
        ]
        indexes = [
            models.Index(fields=["status", "scheduled_for"], name="accounts_deletion_due_idx"),
        ]
