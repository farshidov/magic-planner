import uuid

from django.conf import settings
from django.db import models
from django.db.models import F, Q

from graph.models import WorkItem, Workspace
from planning.models import StrategicCommitment


class FocusBlock(models.Model):
    """A scheduled time slot. It is intent, never proof that work happened."""

    STATUS_PLANNED = "planned"
    STATUS_ELAPSED_UNCONFIRMED = "elapsed_unconfirmed"
    STATUS_CONFIRMED_WORKED = "confirmed_worked"
    STATUS_UNSCHEDULED = "unscheduled"
    STATUS_CANCELLED = "cancelled"
    STATUS_CHOICES = [
        (STATUS_PLANNED, "برنامه‌ریزی‌شده"),
        (STATUS_ELAPSED_UNCONFIRMED, "در انتظار گزارش"),
        (STATUS_CONFIRMED_WORKED, "کار انجام شد"),
        (STATUS_UNSCHEDULED, "انجام نشد"),
        (STATUS_CANCELLED, "لغو شد"),
    ]

    SOURCE_MANUAL = "manual"
    SOURCE_WEEKLY_PLAN = "weekly_plan"
    SOURCE_AUTO_SCHEDULE = "auto_schedule"
    SOURCE_RESCHEDULE = "reschedule"
    SOURCE_CHOICES = [
        (SOURCE_MANUAL, "دستی"),
        (SOURCE_WEEKLY_PLAN, "برنامهٔ هفتگی"),
        (SOURCE_AUTO_SCHEDULE, "زمان‌بندی خودکار"),
        (SOURCE_RESCHEDULE, "زمان‌بندی دوباره"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    workspace = models.ForeignKey(
        Workspace, on_delete=models.CASCADE, related_name="focus_blocks"
    )
    task = models.ForeignKey(
        WorkItem, on_delete=models.PROTECT, related_name="focus_blocks"
    )
    strategic_commitment = models.ForeignKey(
        StrategicCommitment,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="focus_blocks",
    )
    scheduled_start = models.DateTimeField()
    scheduled_end = models.DateTimeField()
    timezone_name = models.CharField(max_length=64)
    status = models.CharField(max_length=24, choices=STATUS_CHOICES, default=STATUS_PLANNED)
    source = models.CharField(max_length=24, choices=SOURCE_CHOICES, default=SOURCE_MANUAL)
    sync_version = models.PositiveIntegerField(default=1)
    last_synced_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("scheduled_start", "id")
        indexes = [
            models.Index(fields=["workspace", "scheduled_start", "status"], name="focus_ws_start_status_idx"),
            models.Index(fields=["task", "scheduled_start"], name="focus_task_start_idx"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=Q(scheduled_end__gt=F("scheduled_start")),
                name="focus_block_positive_range",
            ),
        ]


class ExecutionRecord(models.Model):
    """Append-only check-in and execution evidence for a work item."""

    KIND_CHECKIN = "checkin"
    KIND_CORRECTION = "correction"
    KIND_UNDO = "undo"
    KIND_CHOICES = [
        (KIND_CHECKIN, "گزارش انجام"),
        (KIND_CORRECTION, "اصلاح گزارش"),
        (KIND_UNDO, "لغو گزارش"),
    ]

    RESULT_DONE = "done"
    RESULT_PARTLY = "partly"
    RESULT_DID_NOT_START = "did_not_start"
    RESULT_CHOICES = [
        (RESULT_DONE, "انجام شد"),
        (RESULT_PARTLY, "بخشی انجام شد"),
        (RESULT_DID_NOT_START, "شروع نشد"),
    ]

    DURATION_USER = "user_reported"
    DURATION_TIMER = "timer"
    DURATION_IMPORTED = "imported"
    DURATION_CHOICES = [
        (DURATION_USER, "گزارش کاربر"),
        (DURATION_TIMER, "زمان‌سنج"),
        (DURATION_IMPORTED, "ورودی"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    workspace = models.ForeignKey(
        Workspace, on_delete=models.CASCADE, related_name="execution_records"
    )
    task = models.ForeignKey(
        WorkItem, on_delete=models.PROTECT, related_name="execution_records"
    )
    commitment = models.ForeignKey(
        StrategicCommitment,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="execution_records",
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="execution_records",
    )
    kind = models.CharField(max_length=16, choices=KIND_CHOICES, default=KIND_CHECKIN)
    result = models.CharField(max_length=24, choices=RESULT_CHOICES, null=True, blank=True)
    actual_minutes = models.PositiveSmallIntegerField(null=True, blank=True)
    # Immutable estimate at the time of this evidence; corrections preserve the original snapshot.
    estimated_minutes_snapshot = models.PositiveSmallIntegerField(null=True, blank=True)
    duration_source = models.CharField(max_length=16, choices=DURATION_CHOICES, null=True, blank=True)
    friction = models.CharField(max_length=500, blank=True, default="")
    reported_at = models.DateTimeField()
    # Snapshot the user's active local date; legacy rows stay null because their
    # historical local date cannot be reconstructed reliably.
    reported_on = models.DateField(null=True, blank=True)
    expected_revision = models.DateTimeField()
    resulting_revision = models.DateTimeField()
    previous_status = models.CharField(max_length=16, choices=WorkItem.STATUS_CHOICES)
    # Present only when the user explicitly completed and ended this series.
    ended_recurrence = models.CharField(max_length=16, null=True, blank=True)
    ended_remind_time = models.TimeField(null=True, blank=True)
    previous_commitment_status = models.CharField(max_length=16, blank=True, default="")
    previous_commitment_completed_at = models.DateTimeField(null=True, blank=True)
    previous_focus_block_status = models.CharField(max_length=24, blank=True, default="")
    focus_block = models.ForeignKey(
        FocusBlock,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="execution_records",
    )
    corrects = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.PROTECT, related_name="corrections"
    )
    reverses = models.OneToOneField(
        "self", null=True, blank=True, on_delete=models.PROTECT, related_name="undo_record"
    )
    spawned_item_id = models.UUIDField(null=True, blank=True)
    idempotency_key = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-reported_at", "-id")
        indexes = [
            models.Index(fields=["workspace", "task", "-reported_at"], name="execution_task_history_idx"),
            models.Index(fields=["workspace", "-reported_at"], name="execution_ws_history_idx"),
            models.Index(fields=["workspace", "reported_on"], name="execution_ws_localday_idx"),
        ]
        constraints = [
            models.UniqueConstraint(fields=["workspace", "idempotency_key"], name="execution_idem_ws_key_uniq"),
            models.CheckConstraint(
                condition=(Q(actual_minutes__isnull=True, duration_source__isnull=True) | Q(actual_minutes__gt=0, duration_source__isnull=False)),
                name="execution_duration_source_pair",
            ),
            models.CheckConstraint(
                condition=Q(actual_minutes__isnull=True) | Q(actual_minutes__lte=1440),
                name="execution_duration_at_most_day",
            ),
            models.CheckConstraint(
                condition=Q(estimated_minutes_snapshot__isnull=True)
                | (Q(estimated_minutes_snapshot__gte=1) & Q(estimated_minutes_snapshot__lte=1440)),
                name="execution_estimate_snapshot_range",
            ),
            models.CheckConstraint(
                condition=(
                    Q(kind="undo", result__isnull=True, reverses__isnull=False)
                    | (Q(kind__in=["checkin", "correction"], result__isnull=False, reverses__isnull=True))
                ),
                name="execution_kind_result_relation",
            ),
            models.CheckConstraint(
                condition=Q(corrects__isnull=True) | Q(kind="correction"),
                name="execution_correction_relation",
            ),
        ]

    def __str__(self):
        return f"{self.kind}:{self.result or 'undo'}:{self.task_id}"


class Decomposition(models.Model):
    TRIGGER_REPEATED_PARTLY = "repeated_partly"
    TRIGGER_USER_REQUESTED = "user_requested"
    TRIGGER_PLANNER_SUGGESTED = "planner_suggested"
    TRIGGER_CHOICES = [
        (TRIGGER_REPEATED_PARTLY, "تکرار گزارش بخشی"),
        (TRIGGER_USER_REQUESTED, "درخواست کاربر"),
        (TRIGGER_PLANNER_SUGGESTED, "پیشنهاد برنامه‌ریز"),
    ]
    STATUS_PROPOSED = "proposed"
    STATUS_ACCEPTED = "accepted"
    STATUS_REJECTED = "rejected"
    STATUS_CHOICES = [
        (STATUS_PROPOSED, "پیشنهاد شده"),
        (STATUS_ACCEPTED, "پذیرفته شده"),
        (STATUS_REJECTED, "رد شده"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    workspace = models.ForeignKey(Workspace, on_delete=models.CASCADE, related_name="decompositions")
    source_task = models.ForeignKey(WorkItem, on_delete=models.PROTECT, related_name="decompositions")
    source_evidence = models.ForeignKey(
        ExecutionRecord, null=True, blank=True, on_delete=models.PROTECT, related_name="decompositions"
    )
    proposal_draft = models.OneToOneField(
        "graph.Draft", null=True, blank=True, on_delete=models.PROTECT, related_name="decomposition"
    )
    trigger = models.CharField(max_length=24, choices=TRIGGER_CHOICES, default=TRIGGER_REPEATED_PARTLY)
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=STATUS_PROPOSED)
    source_revision = models.DateTimeField()
    attachment_snapshot = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)
    accepted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["workspace", "source_task", "created_at"], name="decomp_ws_source_time_idx")]


class DecompositionResult(models.Model):
    decomposition = models.ForeignKey(Decomposition, on_delete=models.PROTECT, related_name="results")
    generated_task = models.ForeignKey(WorkItem, on_delete=models.PROTECT, related_name="decomposition_results")
    ordinal = models.PositiveSmallIntegerField()

    class Meta:
        ordering = ["ordinal"]
        constraints = [
            models.UniqueConstraint(fields=["decomposition", "generated_task"], name="decomp_task_uniq"),
            models.UniqueConstraint(fields=["decomposition", "ordinal"], name="decomp_ordinal_uniq"),
        ]
