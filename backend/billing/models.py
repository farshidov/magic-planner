import uuid

from django.conf import settings
from django.db import models


class Plan(models.Model):
    slug = models.SlugField(unique=True)
    name = models.CharField(max_length=80)
    monthly_request_limit = models.PositiveIntegerField(
        null=True, blank=True, help_text="خالی = نامحدود"
    )
    monthly_ai_limit = models.PositiveIntegerField(null=True, blank=True)
    is_active = models.BooleanField(default=True)
    # Stripe/cart hooks for later.
    stripe_price_id = models.CharField(max_length=120, blank=True, default="")
    stripe_annual_price_id = models.CharField(max_length=120, blank=True, default="")
    currency = models.CharField(max_length=3, blank=True, default="")
    monthly_price_minor = models.PositiveIntegerField(null=True, blank=True)
    annual_price_minor = models.PositiveIntegerField(null=True, blank=True)
    commercially_eligible = models.BooleanField(default=False)
    entitlements = models.JSONField(default=list)
    sort_order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "slug"]

    def __str__(self) -> str:
        return self.name


class Subscription(models.Model):
    STATUS_TRIALING = "trialing"
    STATUS_ACTIVE = "active"
    STATUS_CANCELED = "canceled"
    STATUS_PAST_DUE = "past_due"
    STATUS_EXPIRED = "expired"
    STATUS_CHOICES = [
        (STATUS_TRIALING, "آزمایشی"),
        (STATUS_ACTIVE, "فعال"),
        (STATUS_CANCELED, "لغو"),
        (STATUS_PAST_DUE, "بدهی"),
        (STATUS_EXPIRED, "پایان‌یافته"),
    ]
    PROVIDER_NONE = "none"
    PROVIDER_STRIPE = "stripe"
    PROVIDER_CHOICES = [
        (PROVIDER_NONE, "بدون پرداخت‌یار"),
        (PROVIDER_STRIPE, "Stripe"),
    ]

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="subscription"
    )
    plan = models.ForeignKey(Plan, on_delete=models.PROTECT, related_name="subscriptions")
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=STATUS_ACTIVE)
    started_at = models.DateTimeField(auto_now_add=True)
    trial_started_at = models.DateTimeField(null=True, blank=True)
    trial_ends_at = models.DateTimeField(null=True, blank=True)
    current_period_start = models.DateTimeField(null=True, blank=True)
    current_period_end = models.DateTimeField(null=True, blank=True)
    cancel_at_period_end = models.BooleanField(default=False)
    provider = models.CharField(max_length=16, choices=PROVIDER_CHOICES, default=PROVIDER_NONE)
    provider_customer_id = models.CharField(max_length=120, blank=True, default="")
    provider_subscription_id = models.CharField(max_length=120, blank=True, default="")
    provider_event_created_at = models.DateTimeField(null=True, blank=True)
    stripe_customer_id = models.CharField(max_length=120, blank=True, default="")
    notes = models.CharField(max_length=255, blank=True, default="")

    def __str__(self) -> str:
        return f"{self.user} · {self.plan.slug}"


class UsageDay(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="usage_days"
    )
    day = models.DateField(db_index=True)
    request_count = models.PositiveIntegerField(default=0)
    ai_count = models.PositiveIntegerField(default=0)

    class Meta:
        unique_together = [("user", "day")]
        ordering = ["-day"]


class AiUsageEvent(models.Model):
    """Provider receipt; unconfirmed live measurements can be reconciled."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="ai_usage_events"
    )
    workspace = models.ForeignKey(
        "graph.Workspace", on_delete=models.CASCADE, related_name="ai_usage_events"
    )
    provider = models.CharField(max_length=24)
    service = models.CharField(max_length=24)
    model = models.CharField(max_length=96)
    requested_model = models.CharField(max_length=96, blank=True, default="")
    request_id = models.CharField(max_length=160, blank=True, default="")
    decision_key = models.CharField(max_length=96, blank=True, default="")
    correlation_id = models.CharField(max_length=160, blank=True, default="")
    status = models.CharField(max_length=24, default="complete")
    error_code = models.CharField(max_length=64, blank=True, default="")
    usage_source = models.CharField(max_length=24, default="provider")
    input_tokens = models.PositiveBigIntegerField(null=True, blank=True, default=None)
    output_tokens = models.PositiveBigIntegerField(null=True, blank=True, default=None)
    reasoning_tokens = models.PositiveBigIntegerField(null=True, blank=True, default=None)
    cached_input_tokens = models.PositiveBigIntegerField(null=True, blank=True, default=None)
    cache_write_tokens = models.PositiveBigIntegerField(null=True, blank=True, default=None)
    total_tokens = models.PositiveBigIntegerField(null=True, blank=True, default=None)
    duration_seconds = models.DecimalField(max_digits=14, decimal_places=3, null=True, blank=True, default=None)
    call_duration_ms = models.PositiveBigIntegerField(null=True, blank=True, default=None)
    cost_microusd = models.PositiveBigIntegerField(null=True, blank=True, default=None)
    currency = models.CharField(max_length=3, default="USD")
    pricing_version = models.CharField(max_length=64, blank=True, default="")
    metadata = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["provider", "request_id"],
                condition=~models.Q(request_id=""),
                name="billing_ai_usage_provider_request_uniq",
            )
        ]
        indexes = [
            models.Index(fields=["user", "created_at"], name="billing_ai_usage_user_time_idx"),
            models.Index(fields=["workspace", "model", "created_at"], name="ai_usage_model_time_idx"),
            models.Index(fields=["provider", "service", "created_at"], name="ai_usage_provider_time_idx"),
        ]


class AiUsageDay(models.Model):
    """Daily aggregate keyed by user, provider, service and model."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="ai_usage_days"
    )
    workspace = models.ForeignKey(
        "graph.Workspace", on_delete=models.CASCADE, related_name="ai_usage_days"
    )
    day = models.DateField()
    provider = models.CharField(max_length=24)
    service = models.CharField(max_length=24)
    model = models.CharField(max_length=96)
    request_count = models.PositiveIntegerField(default=0)
    unknown_usage_count = models.PositiveIntegerField(default=0)
    unpriced_count = models.PositiveIntegerField(default=0)
    unconfirmed_count = models.PositiveIntegerField(default=0)
    call_duration_ms = models.PositiveBigIntegerField(default=0)
    input_tokens = models.PositiveBigIntegerField(default=0)
    output_tokens = models.PositiveBigIntegerField(default=0)
    reasoning_tokens = models.PositiveBigIntegerField(default=0)
    cached_input_tokens = models.PositiveBigIntegerField(default=0)
    cache_write_tokens = models.PositiveBigIntegerField(default=0)
    duration_seconds = models.DecimalField(max_digits=14, decimal_places=3, default=0)
    cost_microusd = models.PositiveBigIntegerField(default=0)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "workspace", "day", "provider", "service", "model"],
                name="billing_ai_usage_day_key_uniq",
            )
        ]
        indexes = [
            models.Index(fields=["user", "day"], name="billing_ai_usage_day_user_idx"),
            models.Index(fields=["workspace", "day"], name="billing_ai_usage_day_ws_idx"),
        ]


class BillingProviderEvent(models.Model):
    STATUS_PROCESSED = "processed"
    STATUS_IGNORED = "ignored"
    STATUS_OUT_OF_ORDER = "out_of_order"
    STATUS_CHOICES = [
        (STATUS_PROCESSED, "پردازش‌شده"),
        (STATUS_IGNORED, "نادیده‌گرفته‌شده"),
        (STATUS_OUT_OF_ORDER, "قدیمی‌تر از وضعیت جاری"),
    ]

    id = models.BigAutoField(primary_key=True)
    provider = models.CharField(max_length=16, default=Subscription.PROVIDER_STRIPE)
    event_id = models.CharField(max_length=120)
    event_type = models.CharField(max_length=100)
    event_created_at = models.DateTimeField(null=True, blank=True)
    object_id = models.CharField(max_length=120, blank=True, default="")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True,
        on_delete=models.SET_NULL, related_name="billing_provider_events",
    )
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_IGNORED)
    # Store only normalized IDs/status/periods; never card, address, email, or raw webhook payloads.
    safe_snapshot = models.JSONField(default=dict)
    processed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["provider", "event_id"], name="billing_provider_event_uniq"),
        ]
        indexes = [
            models.Index(fields=["user", "processed_at"], name="billing_event_user_time_idx"),
            models.Index(fields=["object_id", "event_created_at"], name="billing_event_object_time_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.provider}:{self.event_id}:{self.status}"


class CheckoutReservation(models.Model):
    """One provider attempt for a subscription until Stripe confirms a terminal outcome."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    subscription = models.OneToOneField(Subscription, on_delete=models.CASCADE)
    interval = models.CharField(max_length=8)
    request_payload = models.JSONField()
    expires_at = models.DateTimeField()
    created_at = models.DateTimeField(auto_now_add=True)
    provider_session_id = models.CharField(max_length=120, blank=True)
    provider_subscription_id = models.CharField(max_length=120, blank=True)
    status = models.CharField(max_length=8, default="pending")
