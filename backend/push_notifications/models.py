import uuid

from django.conf import settings
from django.db import models

from graph.models import Workspace


class WebPushSubscription(models.Model):
    """A browser-owned Web Push endpoint. Endpoint and auth keys are never returned by the API."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="web_push_subscriptions"
    )
    device_id = models.UUIDField()
    registration_id = models.UUIDField(default=uuid.uuid4, editable=False)
    endpoint = models.URLField(max_length=2048, blank=True)
    endpoint_hash = models.CharField(max_length=64, unique=True)
    p256dh = models.CharField(max_length=256, blank=True)
    auth = models.CharField(max_length=128, blank=True)
    browser = models.CharField(max_length=64, blank=True, default="")
    platform = models.CharField(max_length=64, blank=True, default="")
    enabled = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    last_success_at = models.DateTimeField(null=True, blank=True)
    last_seen_app_version = models.CharField(max_length=24, blank=True, default="")
    last_seen_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["user", "device_id"], name="push_sub_user_device_uniq"),
        ]
        indexes = [models.Index(fields=["user", "enabled"], name="push_sub_user_enabled_idx")]

    def __str__(self):
        return f"Web Push device {self.device_id} for user {self.user_id}"


class DailyPushDelivery(models.Model):
    KIND_MORNING_DIGEST = "morning_digest"
    KIND_NIGHT_SUMMARY = "night_summary"
    DELIVERY_KIND_CHOICES = [
        (KIND_MORNING_DIGEST, "مرور صبح"),
        (KIND_NIGHT_SUMMARY, "جمع‌بندی شب"),
    ]
    STATUS_SCHEDULED = "scheduled"
    STATUS_SENDING = "sending"
    STATUS_SENT = "sent"
    STATUS_SKIPPED = "skipped"
    STATUS_FAILED = "failed"
    STATUS_UNKNOWN = "unknown"
    STATUS_CHOICES = [
        (STATUS_SCHEDULED, "زمان‌بندی‌شده"),
        (STATUS_SENDING, "در حال ارسال"),
        (STATUS_SENT, "پذیرفته‌شده"),
        (STATUS_SKIPPED, "ردشده طبق سیاست"),
        (STATUS_FAILED, "ارسال ناموفق"),
        (STATUS_UNKNOWN, "نتیجه نامعلوم"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    workspace = models.ForeignKey(Workspace, on_delete=models.CASCADE, related_name="daily_push_deliveries")
    subscription = models.ForeignKey(
        WebPushSubscription, on_delete=models.CASCADE, related_name="daily_deliveries"
    )
    local_date = models.DateField()
    delivery_kind = models.CharField(
        max_length=24, choices=DELIVERY_KIND_CHOICES, default=KIND_MORNING_DIGEST
    )
    planned_for = models.DateTimeField(null=True, blank=True)
    schedule_signature = models.CharField(max_length=128, blank=True, default="")
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=STATUS_SCHEDULED)
    attempt_started_at = models.DateTimeField(null=True, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    error_code = models.CharField(max_length=48, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["local_date", "planned_for", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["subscription", "local_date", "delivery_kind"], name="push_delivery_sub_day_kind_uniq"
            ),
        ]
        indexes = [
            models.Index(fields=["status", "planned_for"], name="push_delivery_due_idx"),
            models.Index(fields=["workspace", "local_date"], name="push_delivery_ws_day_idx"),
        ]


class ReleasePushDelivery(models.Model):
    """One immutable release announcement identity per subscribed device."""

    STATUS_SCHEDULED = "scheduled"
    STATUS_SENDING = "sending"
    STATUS_SENT = "sent"
    STATUS_SKIPPED = "skipped"
    STATUS_FAILED = "failed"
    STATUS_UNKNOWN = "unknown"
    STATUS_CHOICES = [
        (STATUS_SCHEDULED, "زمان‌بندی‌شده"),
        (STATUS_SENDING, "در حال ارسال"),
        (STATUS_SENT, "پذیرفته‌شده"),
        (STATUS_SKIPPED, "ردشده طبق سیاست"),
        (STATUS_FAILED, "ارسال ناموفق"),
        (STATUS_UNKNOWN, "نتیجه نامعلوم"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    workspace = models.ForeignKey(Workspace, on_delete=models.CASCADE, related_name="release_push_deliveries")
    subscription = models.ForeignKey(
        WebPushSubscription, on_delete=models.CASCADE, related_name="release_deliveries"
    )
    release_version = models.CharField(max_length=24)
    planned_for = models.DateTimeField()
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=STATUS_SCHEDULED)
    attempt_started_at = models.DateTimeField(null=True, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    error_code = models.CharField(max_length=64, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["planned_for", "id"]
        constraints = [models.UniqueConstraint(
            fields=["subscription", "release_version"], name="push_release_sub_version_uniq"
        )]
        indexes = [
            models.Index(fields=["status", "planned_for"], name="push_release_due_idx"),
            models.Index(fields=["workspace", "release_version"], name="push_release_ws_ver_idx"),
        ]


class ItemPushDelivery(models.Model):
    """Durable, per-device item reminder identity.

    ``source_local_date`` is the user's original due date and remains stable
    when quiet hours shift the planned instant over midnight.
    """

    EVENT_EXPLICIT_TIME = "explicit_time"
    EVENT_DUE_FALLBACK = "due_fallback"
    EVENT_SNOOZE = "snooze"
    EVENT_NUDGE = "nudge"  # retired feature ("ask about the top task"); kept so old rows still read
    EVENT_CHOICES = [
        (EVENT_EXPLICIT_TIME, "زمان صریح"), (EVENT_DUE_FALLBACK, "سررسید"),
        (EVENT_SNOOZE, "تعویق"), (EVENT_NUDGE, "پرسش مهم‌ترین کار"),
    ]
    # Due-day reminders, planned by the materializer. Snooze and nudge rows are user/scheduler
    # follow-ups that never consume or supersede them.
    BASE_EVENTS = (EVENT_EXPLICIT_TIME, EVENT_DUE_FALLBACK)
    FOLLOW_UP_EVENTS = (EVENT_SNOOZE, EVENT_NUDGE)
    STATUS_SCHEDULED = "scheduled"
    STATUS_SENDING = "sending"
    STATUS_SENT = "sent"
    STATUS_SKIPPED = "skipped"
    STATUS_FAILED = "failed"
    STATUS_UNKNOWN = "unknown"
    STATUS_CHOICES = [
        (STATUS_SCHEDULED, "زمان‌بندی‌شده"), (STATUS_SENDING, "در حال ارسال"),
        (STATUS_SENT, "پذیرفته‌شده"), (STATUS_SKIPPED, "ردشده طبق سیاست"),
        (STATUS_FAILED, "ارسال ناموفق"), (STATUS_UNKNOWN, "نتیجه نامعلوم"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    workspace = models.ForeignKey(Workspace, on_delete=models.CASCADE, related_name="item_push_deliveries")
    subscription = models.ForeignKey(WebPushSubscription, on_delete=models.CASCADE, related_name="item_deliveries")
    work_item = models.ForeignKey("graph.WorkItem", on_delete=models.CASCADE, related_name="item_push_deliveries")
    source_local_date = models.DateField()
    event_kind = models.CharField(max_length=16, choices=EVENT_CHOICES)
    # 0 for the due-day reminder; each snooze of the same item/day adds a row 1, 2, …;
    # for a nudge it is the slot number of that local day.
    sequence = models.PositiveSmallIntegerField(default=0)
    planned_for = models.DateTimeField()
    requested_time = models.TimeField(null=True, blank=True)
    timezone_name = models.CharField(max_length=64, default="Asia/Tehran")
    source_revision = models.CharField(max_length=64)
    schedule_signature = models.CharField(max_length=128)
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=STATUS_SCHEDULED)
    attempt_started_at = models.DateTimeField(null=True, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    error_code = models.CharField(max_length=64, blank=True, default="")
    # Failed provider attempts that were put back in the queue (timeout, 429, 5xx). A retry
    # waits for its backoff after ``attempt_started_at``; see services.ITEM_RETRY_BACKOFF_SECONDS.
    attempt_count = models.PositiveSmallIntegerField(default=0)
    # Set once when a notification button (انجام شد / تعویق / کنار گذاشتن) used this delivery's token.
    acted_at = models.DateTimeField(null=True, blank=True)
    acted_action = models.CharField(max_length=16, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["planned_for", "id"]
        constraints = [models.UniqueConstraint(
            fields=["subscription", "work_item", "source_local_date", "event_kind", "sequence"],
            name="push_item_sub_item_day_kind_seq_uniq",
        )]
        indexes = [
            models.Index(fields=["status", "planned_for"], name="push_item_due_idx"),
            models.Index(fields=["workspace", "source_local_date"], name="push_item_ws_day_idx"),
        ]
