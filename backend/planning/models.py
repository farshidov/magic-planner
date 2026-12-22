import uuid

from django.conf import settings
from django.db import models
from django.db.models import Q

from graph.models import WorkItem, Workspace


class PrimaryFocusAssignment(models.Model):
    SOURCE_USER = "user"
    SOURCE_REVIEW = "review"
    SOURCE_ONBOARDING = "onboarding"
    SOURCE_CHOICES = [
        (SOURCE_USER, "کاربر"),
        (SOURCE_REVIEW, "بازبینی"),
        (SOURCE_ONBOARDING, "آغاز کار"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    workspace = models.ForeignKey(
        Workspace, on_delete=models.CASCADE, related_name="primary_focus_assignments"
    )
    objective = models.ForeignKey(
        WorkItem,
        on_delete=models.PROTECT,
        related_name="primary_focus_assignments",
        limit_choices_to={"okr_level": WorkItem.OKR_OBJECTIVE},
    )
    source = models.CharField(max_length=16, choices=SOURCE_CHOICES, default=SOURCE_USER)
    started_at = models.DateTimeField()
    ended_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="created_focus_assignments",
    )

    class Meta:
        ordering = ("-started_at", "-id")
        indexes = [models.Index(fields=["workspace", "-started_at"], name="planning_focus_ws_time_idx")]
        constraints = [
            models.UniqueConstraint(fields=["workspace"], condition=Q(ended_at__isnull=True), name="planning_one_active_focus_ws"),
            models.CheckConstraint(condition=Q(ended_at__isnull=True) | Q(ended_at__gte=models.F("started_at")), name="planning_focus_ends_after_start"),
        ]


class StrategicCommitment(models.Model):
    STATUS_PLANNED = "planned"
    STATUS_ACTIVE = "active"
    STATUS_COMPLETED = "completed"
    STATUS_MISSED = "missed"
    STATUS_RESCHEDULED = "rescheduled"
    STATUS_CANCELLED = "cancelled"
    STATUS_CHOICES = [
        (STATUS_PLANNED, "برنامه‌ریزی‌شده"),
        (STATUS_ACTIVE, "در حال اجرا"),
        (STATUS_COMPLETED, "انجام‌شده"),
        (STATUS_MISSED, "از دست‌رفته"),
        (STATUS_RESCHEDULED, "زمان‌بندی دوباره"),
        (STATUS_CANCELLED, "لغوشده"),
    ]
    SOURCE_WEEKLY_PLAN = "weekly_plan"
    SOURCE_DAILY_RECOMMENDATION = "daily_recommendation"
    SOURCE_ONBOARDING = "onboarding"
    SOURCE_CHOICES = [
        (SOURCE_WEEKLY_PLAN, "برنامه هفتگی"),
        (SOURCE_DAILY_RECOMMENDATION, "پیشنهاد روزانه"),
        (SOURCE_ONBOARDING, "آغاز کار"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    workspace = models.ForeignKey(
        Workspace, on_delete=models.CASCADE, related_name="strategic_commitments"
    )
    date = models.DateField()
    task = models.ForeignKey(
        WorkItem, on_delete=models.PROTECT, related_name="strategic_commitments"
    )
    primary_focus_assignment = models.ForeignKey(
        PrimaryFocusAssignment,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="commitments",
    )
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=STATUS_PLANNED)
    source = models.CharField(max_length=32, choices=SOURCE_CHOICES)
    rescheduled_from = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.PROTECT, related_name="rescheduled_successors"
    )
    rescheduled_to = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.PROTECT, related_name="rescheduled_predecessors"
    )
    planned_at = models.DateTimeField()
    completed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("date", "planned_at", "id")
        indexes = [
            models.Index(fields=["workspace", "date", "status"], name="planning_commit_ws_date_idx"),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["workspace", "date"],
                condition=Q(status__in=["planned", "active"]),
                name="planning_one_must_win_day",
            ),
            models.CheckConstraint(
                condition=Q(rescheduled_from__isnull=True) | ~Q(rescheduled_from=models.F("pk")),
                name="planning_commit_no_self_from",
            ),
            models.CheckConstraint(
                condition=Q(rescheduled_to__isnull=True) | ~Q(rescheduled_to=models.F("pk")),
                name="planning_commit_no_self_to",
            ),
        ]


class SchedulingPreference(models.Model):
    """Explicit working and protected windows used by deterministic scheduling."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    workspace = models.OneToOneField(
        Workspace, on_delete=models.CASCADE, related_name="scheduling_preferences"
    )
    # ISO weekdays (Monday=1 ... Sunday=7), with local wall-clock boundaries.
    working_windows = models.JSONField(default=list)
    protected_windows = models.JSONField(default=list)
    minimum_focus_minutes = models.PositiveSmallIntegerField(default=30)
    weekly_focus_days = models.PositiveSmallIntegerField(default=4)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(minimum_focus_minutes__gte=15, minimum_focus_minutes__lte=240),
                name="planning_schedule_min_focus_range",
            ),
            models.CheckConstraint(
                condition=Q(weekly_focus_days__gte=1, weekly_focus_days__lte=7),
                name="planning_schedule_focus_days_range",
            ),
        ]


class TaskSchedule(models.Model):
    """A planned execution day kept separate from WorkItem.due_on."""

    SOURCE_USER = "user"
    SOURCE_AUTOMATION = "automation"
    SOURCE_CHOICES = [
        (SOURCE_USER, "کاربر"),
        (SOURCE_AUTOMATION, "اتوماسیون"),
    ]
    REMIND_PLANNED = "planned"
    REMIND_DEADLINE = "deadline"
    REMIND_CHOICES = [
        (REMIND_PLANNED, "روز انجام"),
        (REMIND_DEADLINE, "سررسید"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    workspace = models.ForeignKey(
        Workspace, on_delete=models.CASCADE, related_name="task_schedules"
    )
    work_item = models.OneToOneField(
        WorkItem, on_delete=models.CASCADE, related_name="task_schedule"
    )
    planned_on = models.DateField()
    start_time = models.TimeField(null=True, blank=True)
    duration_minutes = models.PositiveSmallIntegerField(null=True, blank=True)
    timezone_name = models.CharField(max_length=64, default="Asia/Tehran")
    source = models.CharField(max_length=16, choices=SOURCE_CHOICES, default=SOURCE_USER)
    remind_basis = models.CharField(max_length=12, choices=REMIND_CHOICES, default=REMIND_DEADLINE)
    revision = models.PositiveIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [
            models.Index(fields=["workspace", "planned_on"], name="planning_task_sched_day_idx")
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(duration_minutes__isnull=True)
                | (models.Q(duration_minutes__gte=1) & models.Q(duration_minutes__lte=1440)),
                name="planning_task_sched_duration_range",
            )
        ]

    def clean(self):
        from django.core.exceptions import ValidationError

        item_workspace_id = None
        if self.work_item_id:
            item_workspace_id = WorkItem._base_manager.filter(pk=self.work_item_id).values_list("workspace_id", flat=True).first()
        if item_workspace_id and self.workspace_id and item_workspace_id != self.workspace_id:
            raise ValidationError({"workspace": "Work item belongs to another workspace."})

    def save(self, *args, **kwargs):
        # Direct model writes must enforce the same tenant and duration
        # invariants as the serializer/service path.
        # Skip cross-tenant FK validation here so PostgreSQL RLS remains the
        # authoritative failure boundary for rows the caller cannot see.
        self.full_clean(exclude={"workspace", "work_item"})
        return super().save(*args, **kwargs)


class ScheduleProposal(models.Model):
    STATUS_PENDING = "pending"
    STATUS_ACCEPTED = "accepted"
    STATUS_REJECTED = "rejected"
    STATUS_EXPIRED = "expired"
    STATUS_CHOICES = [
        (STATUS_PENDING, "پیش‌نویس"),
        (STATUS_ACCEPTED, "تأییدشده"),
        (STATUS_REJECTED, "ردشده"),
        (STATUS_EXPIRED, "منقضی‌شده"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    workspace = models.ForeignKey(
        Workspace, on_delete=models.CASCADE, related_name="schedule_proposals"
    )
    week_start = models.DateField()
    timezone_name = models.CharField(max_length=64)
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=STATUS_PENDING)
    proposal_data = models.JSONField(default=dict)
    availability_fingerprint = models.CharField(max_length=64)
    expires_at = models.DateTimeField()
    accepted_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("-created_at",)
        indexes = [
            models.Index(fields=["workspace", "week_start", "status"], name="planning_sched_ws_week_idx"),
            models.Index(fields=["workspace", "expires_at"], name="planning_sched_ws_exp_idx"),
        ]


class WeeklyReview(models.Model):
    STATUS_COMPLETED = "completed"
    STATUS_SKIPPED = "skipped"
    STATUS_CHOICES = [
        (STATUS_COMPLETED, "مرور شد"),
        (STATUS_SKIPPED, "رد شد"),
    ]
    REFLECTION_CHOICES = [
        ("outcome_more_time", "نتیجه به زمان بیشتری نیاز دارد"),
        ("actions_not_effective", "این اقدام‌ها مؤثر نبودند"),
        ("external_blocker", "مانع بیرونی وجود داشت"),
        ("metric_mismatch", "این سنجه پیشرفت را نشان نمی‌دهد"),
        ("not_sure", "هنوز مطمئن نیستم"),
        ("skip", "فعلاً نمی‌خواهم پاسخ بدهم"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    workspace = models.ForeignKey(Workspace, on_delete=models.CASCADE, related_name="weekly_reviews")
    week_start = models.DateField(help_text="Saturday, in the user's selected review timezone")
    timezone_name = models.CharField(max_length=64)
    status = models.CharField(max_length=16, choices=STATUS_CHOICES)
    reflection_answer = models.CharField(max_length=32, choices=REFLECTION_CHOICES, blank=True, default="")
    reviewed_at = models.DateTimeField()
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("-week_start",)
        constraints = [
            models.UniqueConstraint(fields=["workspace", "week_start"], name="planning_review_ws_week_uniq"),
        ]
        indexes = [models.Index(fields=["workspace", "week_start"], name="planning_review_ws_week_idx")]


class StrategyExperiment(models.Model):
    LIFECYCLE_DRAFT = "draft"
    LIFECYCLE_ACTIVE = "active"
    LIFECYCLE_COMPLETED = "completed"
    LIFECYCLE_ABANDONED = "abandoned"
    LIFECYCLE_CHOICES = [
        (LIFECYCLE_DRAFT, "پیش‌نویس"),
        (LIFECYCLE_ACTIVE, "در حال اجرا"),
        (LIFECYCLE_COMPLETED, "پایان یافته"),
        (LIFECYCLE_ABANDONED, "متوقف شده"),
    ]
    EVALUATION_NOT_EVALUATED = "not_evaluated"
    EVALUATION_SUPPORTED = "supported"
    EVALUATION_NOT_SUPPORTED = "not_supported"
    EVALUATION_INCONCLUSIVE = "inconclusive"
    EVALUATION_CHOICES = [
        (EVALUATION_NOT_EVALUATED, "هنوز ارزیابی نشده"),
        (EVALUATION_SUPPORTED, "شواهد سازگارند"),
        (EVALUATION_NOT_SUPPORTED, "شواهد سازگار نیستند"),
        (EVALUATION_INCONCLUSIVE, "شواهد کافی نیستند"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    workspace = models.ForeignKey(
        Workspace, on_delete=models.CASCADE, related_name="strategy_experiments"
    )
    key_result = models.ForeignKey(
        WorkItem, on_delete=models.PROTECT, related_name="strategy_experiments",
        limit_choices_to={"okr_level": WorkItem.OKR_KEY_RESULT},
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="created_strategy_experiments"
    )
    title = models.CharField(max_length=200)
    hypothesis = models.TextField(max_length=1200)
    success_signal_text = models.CharField(max_length=500)
    success_signal_schema = models.JSONField(null=True, blank=True)
    lifecycle = models.CharField(max_length=16, choices=LIFECYCLE_CHOICES, default=LIFECYCLE_DRAFT)
    evaluation = models.CharField(
        max_length=20, choices=EVALUATION_CHOICES, default=EVALUATION_NOT_EVALUATED
    )
    started_at = models.DateTimeField(null=True, blank=True)
    review_at = models.DateTimeField()
    ended_at = models.DateTimeField(null=True, blank=True)
    key_result_current_at_start = models.FloatField(null=True, blank=True)
    key_result_target_at_start = models.FloatField(null=True, blank=True)
    evidence_summary = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["review_at", "created_at"]
        indexes = [
            models.Index(fields=["workspace", "lifecycle", "review_at"], name="pl_exp_ws_life_rev_idx"),
            models.Index(fields=["workspace", "updated_at"], name="planning_exp_ws_updated_idx"),
        ]


class ExperimentAction(models.Model):
    ROLE_ACTION = "action"
    ROLE_MEASUREMENT = "measurement"
    ROLE_REVIEW = "review"
    ROLE_CHOICES = [
        (ROLE_ACTION, "اقدام"),
        (ROLE_MEASUREMENT, "اندازه‌گیری"),
        (ROLE_REVIEW, "بازبینی"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    workspace = models.ForeignKey(
        Workspace, on_delete=models.CASCADE, related_name="experiment_actions"
    )
    experiment = models.ForeignKey(
        StrategyExperiment, on_delete=models.CASCADE, related_name="actions"
    )
    work_item = models.ForeignKey(
        WorkItem, on_delete=models.PROTECT, related_name="experiment_actions"
    )
    ordinal = models.PositiveSmallIntegerField()
    role = models.CharField(max_length=16, choices=ROLE_CHOICES, default=ROLE_ACTION)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["ordinal"]
        constraints = [
            models.UniqueConstraint(fields=["experiment", "ordinal"], name="planning_exp_action_order_uniq"),
            models.UniqueConstraint(fields=["experiment", "work_item"], name="planning_exp_action_item_uniq"),
            models.CheckConstraint(condition=Q(ordinal__gte=1) & Q(ordinal__lte=5), name="planning_exp_action_ordinal_range"),
        ]


class StrategyExperimentEvaluation(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    workspace = models.ForeignKey(
        Workspace, on_delete=models.CASCADE, related_name="strategy_experiment_evaluations"
    )
    experiment = models.ForeignKey(
        StrategyExperiment, on_delete=models.CASCADE, related_name="evaluation_history"
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="strategy_experiment_evaluations"
    )
    sequence = models.PositiveSmallIntegerField()
    evaluation = models.CharField(
        max_length=20,
        choices=[choice for choice in StrategyExperiment.EVALUATION_CHOICES if choice[0] != StrategyExperiment.EVALUATION_NOT_EVALUATED],
    )
    evidence_summary = models.TextField(max_length=1200)
    evidence_snapshot = models.JSONField(default=dict)
    evaluated_at = models.DateTimeField()

    class Meta:
        ordering = ["-sequence"]
        constraints = [
            models.UniqueConstraint(fields=["experiment", "sequence"], name="planning_exp_eval_seq_uniq")
        ]
        indexes = [models.Index(fields=["workspace", "evaluated_at"], name="planning_exp_eval_ws_time_idx")]
