from __future__ import annotations

import uuid

from django.conf import settings
from django.db import models


class ProposalJob(models.Model):
    KIND_ATTACH = "hierarchy_attach"
    KIND_ONBOARDING = "onboarding_hierarchy"
    KIND_DECOMPOSITION = "task_decomposition"
    KIND_GOAL_SUGGESTION = "goal_suggestion"
    KIND_PERSONAL_INTERVIEW = "personal_interview"
    KIND_PERSONAL_AUTOFILL = "personal_autofill"
    KIND_CHOICES = [
        (KIND_ATTACH, "Hierarchy attach"),
        (KIND_ONBOARDING, "Onboarding hierarchy"),
        (KIND_DECOMPOSITION, "Task decomposition"),
        (KIND_GOAL_SUGGESTION, "Goal suggestion"),
        (KIND_PERSONAL_INTERVIEW, "Personal interview"),
        (KIND_PERSONAL_AUTOFILL, "Personal autofill"),
    ]
    STATUS_QUEUED = "queued"
    STATUS_RUNNING = "running"
    STATUS_RETRY_WAIT = "retry_wait"
    STATUS_SUCCEEDED = "succeeded"
    STATUS_FAILED = "failed"
    STATUS_DEAD = "dead"
    STATUS_CHOICES = [
        (STATUS_QUEUED, "Queued"),
        (STATUS_RUNNING, "Running"),
        (STATUS_RETRY_WAIT, "Retry wait"),
        (STATUS_SUCCEEDED, "Succeeded"),
        (STATUS_FAILED, "Failed"),
        (STATUS_DEAD, "Dead letter"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    workspace = models.ForeignKey("graph.Workspace", on_delete=models.CASCADE, related_name="proposal_jobs")
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="proposal_jobs")
    kind = models.CharField(max_length=24, choices=KIND_CHOICES, default=KIND_ATTACH)
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=STATUS_QUEUED, db_index=True)
    child_id = models.UUIDField(null=True, blank=True)
    parent_id = models.UUIDField(null=True, blank=True)
    previous_draft_id = models.UUIDField(null=True, blank=True)
    idempotency_key = models.CharField(max_length=64)
    request_hash = models.CharField(max_length=64)
    source_revisions = models.JSONField(default=dict)
    input_data = models.JSONField(default=dict)
    onboarding_session_id = models.UUIDField(null=True, blank=True)
    correlation_id = models.UUIDField(default=uuid.uuid4, unique=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    max_attempts = models.PositiveSmallIntegerField(default=3)
    available_at = models.DateTimeField(db_index=True)
    lease_expires_at = models.DateTimeField(null=True, blank=True)
    claim_token = models.UUIDField(null=True, blank=True)
    provider_dispatched_at = models.DateTimeField(null=True, blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    error_code = models.CharField(max_length=48, blank=True, default="")
    result_draft = models.OneToOneField(
        "graph.Draft", on_delete=models.SET_NULL, null=True, blank=True, related_name="proposal_job"
    )
    provider = models.CharField(max_length=24, blank=True, default="openai")
    model = models.CharField(max_length=80, blank=True, default="")
    provider_usage = models.JSONField(default=dict)
    # Results contain identifiers only, never a copy of interview transcripts.
    result_data = models.JSONField(default=dict)
    prompt_version = models.CharField(max_length=32, blank=True, default="attach-v1")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["workspace", "kind", "idempotency_key"],
                name="jobs_proposal_ws_kind_key_uniq",
            )
        ]
        indexes = [
            models.Index(fields=["status", "available_at"], name="jobs_proposal_status_due_idx"),
            models.Index(fields=["workspace", "created_at"], name="jobs_proposal_ws_created_idx"),
        ]


class OutboxEvent(models.Model):
    STATUS_PENDING = "pending"
    STATUS_CONSUMED = "consumed"
    STATUS_DEAD = "dead"
    STATUS_CHOICES = [
        (STATUS_PENDING, "Pending"),
        (STATUS_CONSUMED, "Consumed"),
        (STATUS_DEAD, "Dead letter"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    workspace = models.ForeignKey("graph.Workspace", on_delete=models.CASCADE, related_name="outbox_events")
    event_type = models.CharField(max_length=48)
    aggregate_id = models.UUIDField()
    # Identifiers only: never put prompt text or proposal content in the broker payload.
    payload = models.JSONField(default=dict)
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default=STATUS_PENDING, db_index=True)
    attempt_count = models.PositiveSmallIntegerField(default=0)
    available_at = models.DateTimeField(db_index=True)
    last_published_at = models.DateTimeField(null=True, blank=True)
    consumed_at = models.DateTimeField(null=True, blank=True)
    last_error_code = models.CharField(max_length=48, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["workspace", "event_type", "aggregate_id"],
                name="jobs_outbox_ws_type_aggregate_uniq",
            )
        ]
        indexes = [
            models.Index(fields=["status", "available_at"], name="jobs_outbox_status_due_idx"),
            models.Index(fields=["workspace", "created_at"], name="jobs_outbox_ws_created_idx"),
        ]
