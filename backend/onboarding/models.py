import uuid

from django.db import models


class OnboardingSession(models.Model):
    STATUS_IN_PROGRESS = "in_progress"
    STATUS_SKIPPED = "skipped"
    STATUS_COMPLETED = "completed"
    STATUS_CHOICES = [
        (STATUS_IN_PROGRESS, "In progress"),
        (STATUS_SKIPPED, "Skipped"),
        (STATUS_COMPLETED, "Completed"),
    ]
    STEP_FOCUS = "focus"
    STEP_BRAIN_DUMP = "brain_dump"
    STEP_PROPOSAL = "proposal"
    STEP_COMMITMENT = "commitment"
    STEP_TODAY = "today"
    STEP_CHOICES = [
        (STEP_FOCUS, "Focus"),
        (STEP_BRAIN_DUMP, "Brain dump"),
        (STEP_PROPOSAL, "Proposal"),
        (STEP_COMMITMENT, "Must Win"),
        (STEP_TODAY, "Today"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    workspace = models.OneToOneField(
        "graph.Workspace", on_delete=models.CASCADE, related_name="onboarding_session"
    )
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=STATUS_IN_PROGRESS)
    step = models.CharField(max_length=16, choices=STEP_CHOICES, default=STEP_FOCUS)
    focus_objective = models.ForeignKey(
        "graph.WorkItem", null=True, blank=True, on_delete=models.PROTECT, related_name="onboarding_sessions"
    )
    brain_dump = models.TextField(blank=True, default="")
    manual_key_result = models.CharField(max_length=300, blank=True, default="")
    manual_initiative = models.CharField(max_length=300, blank=True, default="")
    manual_metric_target = models.FloatField(null=True, blank=True)
    manual_metric_unit = models.CharField(max_length=32, blank=True, default="")
    proposal_draft = models.ForeignKey(
        "graph.Draft", null=True, blank=True, on_delete=models.SET_NULL, related_name="onboarding_sessions"
    )
    proposal_job_id = models.UUIDField(null=True, blank=True)
    first_must_win_visible_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    started_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [models.Index(fields=["status", "step"], name="onboard_status_step_idx")]
