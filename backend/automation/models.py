import uuid

from django.db import models


class AutomationBatch(models.Model):
    STATUS_PROPOSED = "proposed"
    STATUS_WAITING_USER = "waiting_user"
    STATUS_READY = "ready"
    STATUS_APPLIED = "applied"
    STATUS_STALE = "stale"
    STATUS_FAILED = "failed"
    STATUS_UNDONE = "undone"
    STATUS_UNDO_CONFLICT = "undo_conflict"
    STATUS_CHOICES = [
        (STATUS_PROPOSED, "پیشنهادی"),
        (STATUS_WAITING_USER, "در انتظار پاسخ"),
        (STATUS_READY, "آمادهٔ اعمال"),
        (STATUS_APPLIED, "اعمال‌شده"),
        (STATUS_STALE, "قدیمی‌شده"),
        (STATUS_FAILED, "ناموفق"),
        (STATUS_UNDONE, "بازگردانده‌شده"),
        (STATUS_UNDO_CONFLICT, "تعارض در بازگردانی"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    revision = models.PositiveIntegerField(default=1)
    workspace = models.ForeignKey(
        "graph.Workspace", on_delete=models.CASCADE, related_name="automation_batches"
    )
    decision_run_id = models.UUIDField(null=True, blank=True)
    policy_version = models.CharField(max_length=64)
    prompt_versions = models.JSONField(default=dict)
    model_versions = models.JSONField(default=dict)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_PROPOSED)
    operations = models.JSONField(default=list)
    source_revisions = models.JSONField(default=dict)
    before_snapshot = models.JSONField(default=dict)
    after_snapshot = models.JSONField(default=dict)
    evidence_refs = models.JSONField(default=list)
    idempotency_key = models.CharField(max_length=96)
    created_at = models.DateTimeField(auto_now_add=True)
    applied_at = models.DateTimeField(null=True, blank=True)
    undo_expires_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("-created_at",)
        constraints = [
            models.UniqueConstraint(fields=["workspace", "idempotency_key"], name="automation_batch_idem_uniq")
        ]
        indexes = [
            models.Index(fields=["workspace", "status", "created_at"], name="automation_batch_ws_idx")
        ]


class AutomationQuestion(models.Model):
    STATUS_PENDING = "pending"
    STATUS_ANSWERED = "answered"
    STATUS_REJECTED = "rejected"
    STATUS_EXPIRED = "expired"
    STATUS_CHOICES = [
        (STATUS_PENDING, "در انتظار"),
        (STATUS_ANSWERED, "پاسخ‌داده‌شده"),
        (STATUS_REJECTED, "ردشده"),
        (STATUS_EXPIRED, "منقضی‌شده"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    workspace = models.ForeignKey(
        "graph.Workspace", on_delete=models.CASCADE, related_name="automation_questions"
    )
    work_item = models.ForeignKey(
        "graph.WorkItem", null=True, blank=True, on_delete=models.CASCADE, related_name="automation_questions"
    )
    batch = models.ForeignKey(
        AutomationBatch, null=True, blank=True, on_delete=models.CASCADE, related_name="questions"
    )
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=STATUS_PENDING)
    text = models.CharField(max_length=240)
    options = models.JSONField(default=list)
    payload = models.JSONField(default=dict)
    revision = models.PositiveIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("created_at",)
        indexes = [models.Index(fields=["workspace", "status", "created_at"], name="automation_q_ws_status_idx")]
