from __future__ import annotations

import uuid

from django.db import models
from django.db.models import Q


class PersonalProfile(models.Model):
    """Versioned user-confirmed planning context for one workspace."""

    workspace = models.OneToOneField(
        "graph.Workspace", on_delete=models.CASCADE, related_name="personal_profile"
    )
    revision = models.PositiveIntegerField(default=1)
    policy_version = models.CharField(max_length=64, blank=True, default="")
    last_reviewed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)


class PersonalContext(models.Model):
    KIND_ROLE = "role"
    KIND_AREA = "area"
    KIND_PROJECT = "project"
    KIND_CHOICES = [
        (KIND_ROLE, "نقش"),
        (KIND_AREA, "حوزه"),
        (KIND_PROJECT, "پروژه"),
    ]
    PLANNING_DAILY = "daily"
    PLANNING_GOAL_DRIVEN = "goal_driven"
    PLANNING_MIXED = "mixed"
    PLANNING_CHOICES = [
        (PLANNING_DAILY, "روزانه"),
        (PLANNING_GOAL_DRIVEN, "هدف‌محور"),
        (PLANNING_MIXED, "ترکیبی"),
    ]
    SCOPE_MANAGED = "managed"
    SCOPE_BUSY_ONLY = "busy_only"
    SCOPE_CHOICES = [
        (SCOPE_MANAGED, "مدیریت‌شده"),
        (SCOPE_BUSY_ONLY, "فقط زمان اشغال"),
    ]
    STATUS_ACTIVE = "active"
    STATUS_ARCHIVED = "archived"
    STATUS_MERGED = "merged"
    STATUS_CHOICES = [
        (STATUS_ACTIVE, "فعال"),
        (STATUS_ARCHIVED, "بایگانی‌شده"),
        (STATUS_MERGED, "ادغام‌شده"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    workspace = models.ForeignKey(
        "graph.Workspace", on_delete=models.CASCADE, related_name="personal_contexts"
    )
    kind = models.CharField(max_length=16, choices=KIND_CHOICES)
    label = models.CharField(max_length=120)
    aliases = models.JSONField(default=list)
    definition = models.TextField(blank=True, default="")
    included_examples = models.JSONField(default=list)
    excluded_examples = models.JSONField(default=list)
    parent_context = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.PROTECT, related_name="child_contexts"
    )
    planning_mode = models.CharField(max_length=20, choices=PLANNING_CHOICES, blank=True, default="")
    scope_mode = models.CharField(max_length=16, choices=SCOPE_CHOICES, default=SCOPE_MANAGED)
    weekly_capacity_minutes = models.PositiveIntegerField(null=True, blank=True)
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=STATUS_ACTIVE)
    merged_into = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.PROTECT, related_name="merged_contexts"
    )
    revision = models.PositiveIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("created_at", "id")
        indexes = [models.Index(fields=["workspace", "status", "kind"], name="pctx_ws_status_kind_idx")]
        constraints = [
            models.CheckConstraint(
                condition=Q(weekly_capacity_minutes__isnull=True) | Q(weekly_capacity_minutes__lte=10080),
                name="pctx_capacity_week_max",
            ),
            models.CheckConstraint(
                condition=(Q(status="merged", merged_into__isnull=False) | (~Q(status="merged") & Q(merged_into__isnull=True))),
                name="pctx_merged_target_state",
            ),
        ]


class TaskPattern(models.Model):
    STATUS_PROPOSED = "proposed"
    STATUS_CONFIRMED = "confirmed"
    STATUS_ARCHIVED = "archived"
    STATUS_CHOICES = [
        (STATUS_PROPOSED, "پیشنهادی"),
        (STATUS_CONFIRMED, "تأییدشده"),
        (STATUS_ARCHIVED, "بایگانی‌شده"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    workspace = models.ForeignKey(
        "graph.Workspace", on_delete=models.CASCADE, related_name="task_patterns"
    )
    context = models.ForeignKey(
        PersonalContext, null=True, blank=True, on_delete=models.PROTECT, related_name="task_patterns"
    )
    title = models.CharField(max_length=160)
    definition = models.TextField(blank=True, default="")
    positive_examples = models.JSONField(default=list)
    negative_examples = models.JSONField(default=list)
    defaults = models.JSONField(default=dict)
    evidence_refs = models.JSONField(default=list)
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=STATUS_PROPOSED)
    revision = models.PositiveIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("created_at", "id")
        indexes = [models.Index(fields=["workspace", "status"], name="tpattern_ws_status_idx")]


class ContextFact(models.Model):
    SOURCE_EXPLICIT = "explicit"
    SOURCE_OBSERVED = "observed"
    SOURCE_INFERRED = "inferred"
    SOURCE_CHOICES = [
        (SOURCE_EXPLICIT, "صریح"),
        (SOURCE_OBSERVED, "مشاهده‌شده"),
        (SOURCE_INFERRED, "استنباط‌شده"),
    ]
    STATUS_PROPOSED = "proposed"
    STATUS_CONFIRMED = "confirmed"
    STATUS_SUPERSEDED = "superseded"
    STATUS_CHOICES = [
        (STATUS_PROPOSED, "پیشنهادی"),
        (STATUS_CONFIRMED, "تأییدشده"),
        (STATUS_SUPERSEDED, "جایگزین‌شده"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    workspace = models.ForeignKey(
        "graph.Workspace", on_delete=models.CASCADE, related_name="context_facts"
    )
    subject_id = models.CharField(max_length=80)
    field_key = models.CharField(max_length=120)
    typed_value = models.JSONField(default=dict)
    source_kind = models.CharField(max_length=16, choices=SOURCE_CHOICES)
    source_ref = models.CharField(max_length=160, blank=True, default="")
    source_revision = models.PositiveIntegerField(null=True, blank=True)
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=STATUS_PROPOSED)
    confirmed_at = models.DateTimeField(null=True, blank=True)
    valid_from = models.DateTimeField(null=True, blank=True)
    valid_until = models.DateTimeField(null=True, blank=True)
    revision = models.PositiveIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("created_at", "id")
        indexes = [
            models.Index(fields=["workspace", "subject_id", "status"], name="cfact_ws_subject_status_idx"),
            models.Index(fields=["workspace", "field_key", "status"], name="cfact_ws_field_status_idx"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=Q(valid_until__isnull=True) | Q(valid_from__isnull=True) | Q(valid_until__gte=models.F("valid_from")),
                name="cfact_validity_order",
            )
        ]
