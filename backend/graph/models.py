from __future__ import annotations

import uuid

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.core.serializers.json import DjangoJSONEncoder


class Workspace(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    owner = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="workspace"
    )
    name = models.CharField(max_length=120, default="فضای شخصی")
    last_focus_id = models.UUIDField(null=True, blank=True)
    PERSONAL_AUTOMATION_OFF = "off"
    PERSONAL_AUTOMATION_SHADOW = "shadow"
    PERSONAL_AUTOMATION_ACTIVE = "active"
    PERSONAL_AUTOMATION_CHOICES = [
        (PERSONAL_AUTOMATION_OFF, "خاموش"),
        (PERSONAL_AUTOMATION_SHADOW, "ارزیابی سایه"),
        (PERSONAL_AUTOMATION_ACTIVE, "فعال"),
    ]
    personal_automation_mode = models.CharField(
        max_length=12, choices=PERSONAL_AUTOMATION_CHOICES, default=PERSONAL_AUTOMATION_OFF
    )
    personal_automation_policy_version = models.CharField(max_length=64, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self) -> str:
        return f"{self.name} ({self.owner})"

    @property
    def installed_packs(self) -> list[str]:
        return list(self.pack_installs.values_list("pack", flat=True))


class PackInstall(models.Model):
    PACK_OKR = "okr"
    PACK_CHOICES = [
        (PACK_OKR, "اهداف"),
    ]

    workspace = models.ForeignKey(
        Workspace, on_delete=models.CASCADE, related_name="pack_installs"
    )
    pack = models.CharField(max_length=16, choices=PACK_CHOICES)
    installed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = [("workspace", "pack")]


class ActiveWorkItemManager(models.Manager):
    """Hides soft-deleted rows (trash). Reverse managers (children, workspace.items) inherit this."""

    def get_queryset(self):
        return super().get_queryset().filter(deleted_at__isnull=True)


class WorkItem(models.Model):
    OKR_OBJECTIVE = "objective"
    OKR_KEY_RESULT = "key_result"
    OKR_INITIATIVE = "initiative"
    OKR_TASK = "task"
    OKR_CHOICES = [
        (OKR_OBJECTIVE, "هدف"),
        (OKR_KEY_RESULT, "نتیجه کلیدی"),
        (OKR_INITIATIVE, "ابتکار عمل"),
        (OKR_TASK, "وظیفه"),
    ]

    STATUS_NOT_STARTED = "not_started"
    STATUS_IN_PROGRESS = "in_progress"
    STATUS_DONE = "done"
    STATUS_DROPPED = "dropped"
    STATUS_DECOMPOSED = "decomposed"
    STATUS_CHOICES = [
        (STATUS_NOT_STARTED, "شروع نشده"),
        (STATUS_IN_PROGRESS, "در حال انجام"),
        (STATUS_DONE, "انجام شده"),
        (STATUS_DROPPED, "کنار گذاشته شده"),
        (STATUS_DECOMPOSED, "به کارهای کوچک‌تر شکسته شد"),
    ]
    STATUS_ACTIVE = frozenset({STATUS_NOT_STARTED, STATUS_IN_PROGRESS})

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    revision = models.PositiveIntegerField(default=1)
    workspace = models.ForeignKey(
        Workspace, on_delete=models.CASCADE, related_name="items"
    )
    title = models.CharField(max_length=300)
    body = models.TextField(blank=True, default="")
    parent = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="children",
    )
    # Trash: rows stay in the table so history (PROTECT) never blocks a delete.
    deleted_at = models.DateTimeField(null=True, blank=True, db_index=True)
    deleted_batch = models.UUIDField(null=True, blank=True, db_index=True)
    primary_context = models.ForeignKey(
        "personal_context.PersonalContext",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="primary_work_items",
    )
    related_contexts = models.ManyToManyField(
        "personal_context.PersonalContext",
        through="WorkItemContext",
        related_name="related_work_items",
        blank=True,
    )
    task_pattern = models.ForeignKey(
        "personal_context.TaskPattern",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="work_items",
    )
    field_provenance = models.JSONField(default=dict)
    okr_level = models.CharField(max_length=16, choices=OKR_CHOICES, null=True, blank=True)
    is_project = models.BooleanField(default=False)
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=STATUS_NOT_STARTED)
    PRIORITY_CRITICAL = "critical"
    PRIORITY_HIGH = "high"
    PRIORITY_MEDIUM = "medium"
    PRIORITY_LOW = "low"
    PRIORITY_CHOICES = [
        (PRIORITY_CRITICAL, "بحرانی"),
        (PRIORITY_HIGH, "زیاد"),
        (PRIORITY_MEDIUM, "متوسط"),
        (PRIORITY_LOW, "کم"),
    ]

    KR_ACTIVE = "active"
    KR_ACHIEVED_EARLY = "achieved_early"
    KR_SUPERSEDED = "superseded"
    KR_DROPPED = "dropped"
    KR_STATUS_CHOICES = [
        (KR_ACTIVE, "فعال"),
        (KR_ACHIEVED_EARLY, "زودتر تمام شد"),
        (KR_SUPERSEDED, "جایگزین شد"),
        (KR_DROPPED, "کنار گذاشته شده"),
    ]

    due_on = models.DateField(null=True, blank=True)
    defer_on = models.DateField(null=True, blank=True)
    start_on = models.DateField(null=True, blank=True)
    end_on = models.DateField(null=True, blank=True)
    remind_time = models.TimeField(null=True, blank=True)
    theme = models.CharField(max_length=64, blank=True, default="")
    priority = models.CharField(max_length=16, blank=True, default="")
    okr_status = models.CharField(max_length=32, blank=True, default="")
    urgency = models.PositiveSmallIntegerField(null=True, blank=True)
    importance = models.PositiveSmallIntegerField(null=True, blank=True)
    # User-authored task estimate. ExecutionRecord snapshots it when evidence is recorded.
    estimated_minutes = models.PositiveSmallIntegerField(null=True, blank=True)
    metric_target = models.FloatField(null=True, blank=True)
    metric_current = models.FloatField(null=True, blank=True)
    metric_unit = models.CharField(max_length=32, blank=True, default="")
    metric_current_changed_at = models.DateTimeField(null=True, blank=True)
    user_pin_rank = models.IntegerField(null=True, blank=True)
    RECUR_NONE = "none"
    RECUR_DAILY = "daily"
    RECUR_WEEKLY = "weekly"
    RECUR_CHOICES = [
        (RECUR_NONE, "هیچ‌وقت"),
        (RECUR_DAILY, "هر روز"),
        (RECUR_WEEKLY, "هر هفته"),
    ]
    recurrence = models.CharField(max_length=16, choices=RECUR_CHOICES, default=RECUR_NONE)
    recurrence_anchor = models.DateField(null=True, blank=True)
    # One id for every copy of a routine (copied on spawn); the old title match mixed up
    # two routines with the same name.
    series_id = models.UUIDField(null=True, blank=True, db_index=True)
    # Server-owned: when the item last became done (cleared when it leaves done).
    completed_at = models.DateTimeField(null=True, blank=True, db_index=True)
    # A routine ended with its initiative (graph.lifecycle): why, when, and its old cadence.
    recurrence_stop_reason = models.CharField(max_length=32, blank=True, default="")
    recurrence_stopped_at = models.DateTimeField(null=True, blank=True)
    recurrence_stopped_from = models.CharField(max_length=16, blank=True, default="")
    # Intervals while this item was closed (its routines below were paused):
    # [{"start": iso, "end": iso|null, "status": ...}]. Paused days never count as missed.
    pause_log = models.JSONField(default=list, blank=True)
    goal_suggestion_revision = models.CharField(max_length=64, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def save(self, *args, **kwargs):
        """Advance revision for every persisted update, including partial saves."""
        from django.db import transaction

        from django.utils import timezone as dj_timezone

        update_fields = kwargs.get("update_fields")
        if self.recurrence in (self.RECUR_DAILY, self.RECUR_WEEKLY) and self.series_id is None:
            self.series_id = uuid.uuid4()
            if update_fields is not None:
                update_fields = kwargs["update_fields"] = set(update_fields) | {"series_id"}
        if self._state.adding or not self.pk:
            if self.status == self.STATUS_DONE and self.completed_at is None:
                self.completed_at = dj_timezone.now()
            if self.okr_level == self.OKR_KEY_RESULT and self.metric_current is not None:
                with transaction.atomic():
                    super().save(*args, **kwargs)
                    KeyResultReading.objects.create(
                        item=self, revision=self.revision, value=self.metric_current,
                        target=self.metric_target, unit=self.metric_unit,
                    )
                return
            return super().save(*args, **kwargs)

        with transaction.atomic():
            current = (
                type(self).all_objects.select_for_update()
                .filter(pk=self.pk)
                .values("revision", "status", "okr_level", "metric_current", "metric_target",
                        "metric_unit", "metric_current_changed_at")
                .first()
            )
            if current is None:
                return super().save(*args, **kwargs)
            current_status = current["status"]
            self.revision = current["revision"] + 1
            extra = {"revision", "updated_at"}
            if self.status == self.STATUS_DONE and current_status != self.STATUS_DONE:
                self.completed_at = dj_timezone.now()
                extra.add("completed_at")
            elif self.status != self.STATUS_DONE and self.completed_at is not None:
                self.completed_at = None
                extra.add("completed_at")
            if update_fields is not None:
                kwargs["update_fields"] = set(update_fields) | extra
            super().save(*args, **kwargs)
            if self.okr_level == self.OKR_KEY_RESULT or current["okr_level"] == self.OKR_KEY_RESULT:
                self._record_metric_change(current, update_fields)

    def _record_metric_change(self, previous, update_fields):
        # A partial save can hold stale values for fields outside update_fields.
        # Compare only what we actually persisted, under the same row lock.
        fields = ("okr_level", "metric_current", "metric_target", "metric_unit", "metric_current_changed_at")
        values = {key: getattr(self, key) if update_fields is None or key in update_fields else previous[key]
                  for key in fields}
        if all(values[key] == previous[key] for key in fields):
            return
        KeyResultReading.objects.create(
            item=self, revision=self.revision,
            value=values["metric_current"] if values["okr_level"] == self.OKR_KEY_RESULT else None,
            target=values["metric_target"], unit=values["metric_unit"],
        )

    objects = ActiveWorkItemManager()
    all_objects = models.Manager()

    class Meta:
        ordering = ["created_at"]
        constraints = [
            models.CheckConstraint(
                condition=Q(estimated_minutes__isnull=True)
                | (Q(estimated_minutes__gte=1) & Q(estimated_minutes__lte=1440)),
                name="graph_estimate_minutes_range",
            ),
            models.CheckConstraint(
                condition=Q(estimated_minutes__isnull=True) | Q(okr_level="task"),
                name="graph_estimate_task_only",
            ),
        ]

    def __str__(self) -> str:
        return self.title

    def ancestor_ids(self) -> list:
        seen = []
        node = self.parent
        while node is not None:
            if node.pk in seen or node.pk == self.pk:
                break
            seen.append(node.pk)
            node = node.parent
        return seen

    def would_cycle(self, new_parent: "WorkItem | None") -> bool:
        if new_parent is None:
            return False
        if new_parent.pk == self.pk:
            return True
        return self.pk in new_parent.ancestor_ids() or new_parent.pk == self.pk

    def descendant_ids(self) -> set:
        ids = set()
        stack = list(self.children.all())
        while stack:
            child = stack.pop()
            if child.pk in ids:
                continue
            ids.add(child.pk)
            stack.extend(child.children.all())
        return ids


class KeyResultReading(models.Model):
    """Metric snapshots from actual writes. No inferred history for older rows."""

    item = models.ForeignKey(WorkItem, on_delete=models.CASCADE, related_name="metric_readings")
    revision = models.PositiveIntegerField()
    recorded_at = models.DateTimeField(auto_now_add=True)
    value = models.FloatField(null=True)
    target = models.FloatField(null=True)
    unit = models.CharField(max_length=32, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["item", "revision"], name="graph_kr_reading_revision")]


class WorkItemContext(models.Model):
    """Tenant-scoped secondary context membership for a work item."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    workspace = models.ForeignKey(
        Workspace, on_delete=models.CASCADE, related_name="work_item_context_links"
    )
    work_item = models.ForeignKey(
        WorkItem, on_delete=models.CASCADE, related_name="context_links"
    )
    context = models.ForeignKey(
        "personal_context.PersonalContext", on_delete=models.CASCADE, related_name="work_item_links"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["work_item", "context"], name="graph_item_context_uniq"),
        ]
        indexes = [models.Index(fields=["workspace", "context"], name="graph_item_ctx_ws_ctx_idx")]

    def clean(self):
        from django.core.exceptions import ValidationError

        if self.work_item_id and self.workspace_id and self.work_item.workspace_id != self.workspace_id:
            raise ValidationError({"workspace": "Work item belongs to another workspace."})
        if self.context_id and self.workspace_id and self.context.workspace_id != self.workspace_id:
            raise ValidationError({"workspace": "Context belongs to another workspace."})

    def save(self, *args, **kwargs):
        if self.work_item_id and not self.workspace_id:
            self.workspace_id = self.work_item.workspace_id
        self.full_clean()
        return super().save(*args, **kwargs)


class Draft(models.Model):
    KIND_CAPTURE = "capture"
    KIND_COACH = "coach"
    KIND_PRIORITIZE = "prioritize"
    KIND_MEMORY = "memory"
    KIND_ATTACH = "attach"
    KIND_ONBOARDING = "onboarding"
    KIND_DECOMPOSITION = "decomposition"
    KIND_WEEKLY_ADJUSTMENT = "weekly_adjust"
    KIND_EXPERIMENT = "experiment"
    KIND_GOAL_SUGGESTION = "goal_suggestion"
    KIND_GOAL_BREAKDOWN = "goal_breakdown"
    KIND_CHOICES = [
        (KIND_CAPTURE, "capture"),
        (KIND_COACH, "coach"),
        (KIND_PRIORITIZE, "prioritize"),
        (KIND_MEMORY, "memory"),
        (KIND_ATTACH, "attach"),
        (KIND_ONBOARDING, "onboarding"),
        (KIND_DECOMPOSITION, "decomposition"),
        (KIND_WEEKLY_ADJUSTMENT, "weekly adjustment"),
        (KIND_EXPERIMENT, "strategy experiment"),
        (KIND_GOAL_SUGGESTION, "goal suggestion"),
        (KIND_GOAL_BREAKDOWN, "goal breakdown"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    workspace = models.ForeignKey(
        Workspace, on_delete=models.CASCADE, related_name="drafts"
    )
    kind = models.CharField(max_length=16, choices=KIND_CHOICES)
    payload = models.JSONField(default=dict)
    schema_version = models.PositiveSmallIntegerField(default=1)
    source = models.CharField(max_length=24, blank=True, default="")
    validation = models.JSONField(default=dict)
    provenance = models.JSONField(default=dict)
    source_revisions = models.JSONField(default=dict)
    idempotency_key = models.CharField(max_length=64, blank=True, default="")
    expires_at = models.DateTimeField()
    applied_at = models.DateTimeField(null=True, blank=True)
    applied_item = models.ForeignKey(
        WorkItem, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    def is_expired(self) -> bool:
        from django.utils import timezone

        return timezone.now() >= self.expires_at


class IdempotencyRecord(models.Model):
    """Workspace-scoped response cache for safely replayable mutations."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    workspace = models.ForeignKey(
        Workspace, on_delete=models.CASCADE, related_name="idempotency_records"
    )
    operation = models.CharField(max_length=80)
    key = models.CharField(max_length=64)
    request_hash = models.CharField(max_length=64)
    response_status = models.PositiveSmallIntegerField(null=True, blank=True)
    response_payload = models.JSONField(null=True, blank=True, encoder=DjangoJSONEncoder)
    completed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["workspace", "operation", "key"],
                name="graph_idempotency_ws_op_key_uniq",
            )
        ]
        indexes = [models.Index(fields=["workspace", "created_at"], name="graph_idem_ws_created_idx")]


class Preference(models.Model):
    """Per-workspace coach prefs (voice, thinking). Sheet analog: AI_Preferences."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    workspace = models.ForeignKey(
        Workspace, on_delete=models.CASCADE, related_name="preferences"
    )
    key = models.CharField(max_length=64)
    value = models.CharField(max_length=200)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = [("workspace", "key")]


class Memory(models.Model):
    CLASS_STATED = "stated"
    CLASS_INFERRED = "inferred"
    CLASS_FACT = "fact"
    CLASS_CHOICES = [
        (CLASS_STATED, "stated"),
        (CLASS_INFERRED, "inferred"),
        (CLASS_FACT, "fact"),
    ]
    STATUS_ACTIVE = "active"
    STATUS_PROPOSED = "proposed"
    STATUS_ARCHIVED = "archived"
    STATUS_CHOICES = [
        (STATUS_ACTIVE, "active"),
        (STATUS_PROPOSED, "proposed"),
        (STATUS_ARCHIVED, "archived"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    workspace = models.ForeignKey(
        Workspace, on_delete=models.CASCADE, related_name="memories"
    )
    memory_class = models.CharField(max_length=16, choices=CLASS_CHOICES, default=CLASS_INFERRED)
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=STATUS_PROPOSED)
    content = models.CharField(max_length=500)
    source = models.CharField(max_length=32, blank=True, default="")
    confidence = models.FloatField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at"]


class TranscriptSnippet(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    workspace = models.ForeignKey(
        Workspace, on_delete=models.CASCADE, related_name="transcripts"
    )
    text = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
