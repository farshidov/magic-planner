import uuid

from django.db import models
from django.db.models import Q


class InterviewSession(models.Model):
    TRIGGER_SETUP = "setup"
    TRIGGER_MONTHLY = "monthly"
    TRIGGER_EXCEPTION = "exception"
    TRIGGER_USER_REQUESTED = "user_requested"
    TRIGGER_CHOICES = [
        (TRIGGER_SETUP, "آغاز استفاده"),
        (TRIGGER_MONTHLY, "مرور ماهانه"),
        (TRIGGER_EXCEPTION, "کار نامتعارف"),
        (TRIGGER_USER_REQUESTED, "درخواست کاربر"),
    ]
    STATE_SOURCE_SELECTION = "source_selection"
    STATE_OPENING = "opening"
    STATE_MODULE_SELECTION = "module_selection"
    STATE_INTERVIEWING = "interviewing"
    STATE_SUMMARY_REVIEW = "summary_review"
    STATE_CONFIRMED = "confirmed"
    STATE_PAUSED = "paused"
    STATE_CANCELLED = "cancelled"
    STATE_EXPIRED = "expired"
    STATE_CHOICES = [
        (STATE_SOURCE_SELECTION, "انتخاب منبع"),
        (STATE_OPENING, "شروع"),
        (STATE_MODULE_SELECTION, "انتخاب بخش‌ها"),
        (STATE_INTERVIEWING, "مصاحبه"),
        (STATE_SUMMARY_REVIEW, "بازبینی خلاصه"),
        (STATE_CONFIRMED, "تأییدشده"),
        (STATE_PAUSED, "متوقف‌شده"),
        (STATE_CANCELLED, "لغوشده"),
        (STATE_EXPIRED, "منقضی‌شده"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    workspace = models.ForeignKey(
        "graph.Workspace", on_delete=models.CASCADE, related_name="interview_sessions"
    )
    trigger = models.CharField(max_length=20, choices=TRIGGER_CHOICES)
    state = models.CharField(max_length=24, choices=STATE_CHOICES, default=STATE_SOURCE_SELECTION)
    selected_source_ids = models.JSONField(default=list)
    source_selection_revision = models.PositiveIntegerField(default=1)
    selected_modules = models.JSONField(default=list)
    modules_proposed = models.JSONField(default=list)
    question_count = models.PositiveSmallIntegerField(default=0)
    active_elapsed_seconds = models.PositiveIntegerField(default=0)
    active_started_at = models.DateTimeField(null=True, blank=True)
    last_activity_at = models.DateTimeField(null=True, blank=True)
    current_question = models.JSONField(null=True, blank=True)
    checkpoint = models.JSONField(default=dict)
    base_profile_revision = models.PositiveIntegerField(default=1)
    revision = models.PositiveIntegerField(default=1)
    expires_at = models.DateTimeField()
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("-created_at",)
        constraints = [
            models.UniqueConstraint(
                fields=["workspace"],
                condition=Q(state__in=["source_selection", "opening", "module_selection", "interviewing", "summary_review", "paused"]),
                name="interview_one_open_per_ws",
            )
        ]
        indexes = [
            models.Index(fields=["workspace", "state", "updated_at"], name="interview_ws_state_idx")
        ]


class InterviewTurn(models.Model):
    STATUS_PENDING = "pending"
    STATUS_PROCESSED = "processed"
    STATUS_FAILED = "failed"
    STATUS_CHOICES = [
        (STATUS_PENDING, "در انتظار"),
        (STATUS_PROCESSED, "پردازش‌شده"),
        (STATUS_FAILED, "ناموفق"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    session = models.ForeignKey(
        InterviewSession, on_delete=models.CASCADE, related_name="turns"
    )
    workspace = models.ForeignKey(
        "graph.Workspace", on_delete=models.CASCADE, related_name="interview_turns"
    )
    client_event_id = models.CharField(max_length=64)
    question_id = models.CharField(max_length=64, blank=True, default="")
    answer_text = models.TextField(blank=True, default="")
    selected_options = models.JSONField(default=list)
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=STATUS_PENDING)
    expires_at = models.DateTimeField()
    processed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("created_at",)
        constraints = [
            models.UniqueConstraint(fields=["workspace", "client_event_id"], name="interview_turn_event_uniq")
        ]
        indexes = [models.Index(fields=["workspace", "expires_at"], name="interview_turn_exp_idx")]

    def clean(self):
        from django.core.exceptions import ValidationError

        if self.session_id and self.workspace_id and self.session.workspace_id != self.workspace_id:
            raise ValidationError({"workspace": "Session belongs to another workspace."})

