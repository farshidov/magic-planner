import uuid

from django.conf import settings
from django.db import models


class SemanticJudgment(models.Model):
    USE_CASE_MUST_WIN = "must_win_shadow"
    USE_CASE_CHOICES = [(USE_CASE_MUST_WIN, "Must Win shadow signal")]
    STATUS_PENDING = "pending"
    STATUS_RUNNING = "running"
    STATUS_COMPLETE = "complete"
    STATUS_FAILED = "failed"
    STATUS_STALE = "stale"
    STATUS_CHOICES = [
        (STATUS_PENDING, "Pending"),
        (STATUS_RUNNING, "Running"),
        (STATUS_COMPLETE, "Complete"),
        (STATUS_FAILED, "Failed"),
        (STATUS_STALE, "Stale context"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    workspace = models.ForeignKey(
        "graph.Workspace", on_delete=models.CASCADE, related_name="semantic_judgments"
    )
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="semantic_judgments"
    )
    use_case = models.CharField(max_length=32, choices=USE_CASE_CHOICES)
    subject_id = models.UUIDField()
    local_date = models.DateField()
    context_hash = models.CharField(max_length=64)
    context_version = models.CharField(max_length=32)
    policy_version = models.CharField(max_length=32)
    requested_model = models.CharField(max_length=80)
    returned_model = models.CharField(max_length=80, blank=True, default="")
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default=STATUS_PENDING)
    answers = models.JSONField(default=dict)
    input_tokens = models.PositiveIntegerField(null=True, blank=True)
    output_tokens = models.PositiveIntegerField(null=True, blank=True)
    elapsed_ms = models.PositiveIntegerField(null=True, blank=True)
    error_code = models.CharField(max_length=40, blank=True, default="")
    user_overrode_deterministic_pick = models.BooleanField(default=False)
    override_recorded_at = models.DateTimeField(null=True, blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["workspace", "use_case", "subject_id", "local_date", "context_hash"],
                name="jev_shadow_context_uniq",
            )
        ]
        indexes = [
            models.Index(fields=["workspace", "local_date", "status"], name="jev_shadow_ws_day_idx"),
            models.Index(fields=["workspace", "created_at"], name="jev_shadow_ws_time_idx"),
        ]


class SemanticUsageDay(models.Model):
    workspace = models.ForeignKey(
        "graph.Workspace", on_delete=models.CASCADE, related_name="semantic_usage_days"
    )
    day = models.DateField()
    request_count = models.PositiveIntegerField(default=0)
    input_tokens = models.PositiveIntegerField(default=0)
    output_tokens = models.PositiveIntegerField(default=0)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["workspace", "day"], name="jev_usage_ws_day_uniq")
        ]
        indexes = [models.Index(fields=["day"], name="jev_usage_day_idx")]


class DecisionAttempt(models.Model):
    """Durable trace for one LLM candidate and Jev gate attempt."""

    STATUS_PENDING = "pending"
    STATUS_REWRITE = "rewrite"
    STATUS_ACCEPTED = "accepted"
    STATUS_HOLD = "hold"
    STATUS_FAILED = "failed"
    STATUS_CHOICES = [
        (STATUS_PENDING, "Pending"),
        (STATUS_REWRITE, "Rewrite"),
        (STATUS_ACCEPTED, "Accepted"),
        (STATUS_HOLD, "Hold"),
        (STATUS_FAILED, "Failed"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    workspace = models.ForeignKey(
        "graph.Workspace", on_delete=models.CASCADE, related_name="decision_attempts"
    )
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="decision_attempts"
    )
    decision_key = models.CharField(max_length=96)
    run_id = models.UUIDField(default=uuid.uuid4, db_index=True)
    actor = models.CharField(max_length=16, default="llm", choices=[("llm", "LLM"), ("user", "User"), ("code", "Code")])
    subject_type = models.CharField(max_length=64, blank=True, default="")
    subject_id = models.UUIDField(null=True, blank=True)
    attempt = models.PositiveSmallIntegerField(default=1)
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=STATUS_PENDING)
    context_version = models.CharField(max_length=64, blank=True, default="")
    context_hash = models.CharField(max_length=64, blank=True, default="")
    policy_version = models.CharField(max_length=64, blank=True, default="")
    state_snapshot = models.JSONField(default=dict)
    candidate = models.JSONField(default=dict)
    answers = models.JSONField(default=dict)
    questions = models.JSONField(default=dict)
    gate = models.JSONField(default=dict)
    outcome = models.CharField(max_length=32, blank=True, default="")
    user_action = models.CharField(max_length=32, blank=True, default="")
    llm_model = models.CharField(max_length=96, blank=True, default="")
    jev_model = models.CharField(max_length=96, blank=True, default="")
    error_code = models.CharField(max_length=64, blank=True, default="")
    elapsed_ms = models.PositiveIntegerField(null=True, blank=True)
    draft = models.ForeignKey(
        "graph.Draft", null=True, blank=True, on_delete=models.SET_NULL, related_name="decision_attempts"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(fields=["workspace", "run_id", "attempt"], name="decision_run_attempt_uniq"),
            models.CheckConstraint(condition=models.Q(attempt__gte=1, attempt__lte=3), name="decision_attempt_three_max"),
        ]
        indexes = [
            models.Index(fields=["workspace", "decision_key", "created_at"], name="decision_attempt_key_idx"),
            models.Index(fields=["workspace", "context_hash"], name="decision_attempt_ctx_idx"),
        ]


class DecisionSignal(models.Model):
    SOURCE_EXPLICIT = "explicit"
    SOURCE_OBSERVED = "observed"
    SOURCE_INFERRED = "inferred"
    SOURCE_CHOICES = [
        (SOURCE_EXPLICIT, "Explicit"),
        (SOURCE_OBSERVED, "Observed"),
        (SOURCE_INFERRED, "Inferred"),
    ]
    STATUS_PROPOSED = "proposed"
    STATUS_ACTIVE = "active"
    STATUS_ARCHIVED = "archived"
    STATUS_CHOICES = [
        (STATUS_PROPOSED, "Proposed"),
        (STATUS_ACTIVE, "Active"),
        (STATUS_ARCHIVED, "Archived"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    workspace = models.ForeignKey(
        "graph.Workspace", on_delete=models.CASCADE, related_name="decision_signals"
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="decision_signals"
    )
    decision_key = models.CharField(max_length=96)
    kind = models.CharField(max_length=16, default="inference", choices=[("preference", "Preference"), ("inference", "Inference"), ("outcome", "Outcome")])
    scope_key = models.CharField(max_length=160, blank=True, default="")
    value_hash = models.CharField(max_length=64, default="")
    outcome = models.CharField(max_length=16, blank=True, default="")
    value = models.JSONField(default=dict)
    source = models.CharField(max_length=16, choices=SOURCE_CHOICES)
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=STATUS_PROPOSED)
    confidence = models.FloatField(null=True, blank=True)
    observations = models.PositiveIntegerField(default=1)
    last_observed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def save(self, *args, **kwargs):
        from .registry import digest
        self.value_hash = digest(self.value)
        super().save(*args, **kwargs)

    class Meta:
        ordering = ["-updated_at"]
        constraints = [
            models.UniqueConstraint(fields=["workspace", "decision_key", "kind", "scope_key", "source", "value_hash"], name="decision_signal_value_uniq"),
            models.CheckConstraint(condition=models.Q(confidence__isnull=True) | models.Q(confidence__gte=0, confidence__lte=1), name="decision_signal_confidence_range"),
        ]
        indexes = [
            models.Index(fields=["workspace", "decision_key", "status"], name="decision_signal_lookup_idx"),
        ]
