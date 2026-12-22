from __future__ import annotations

import uuid

from django.conf import settings
from django.db import models
from django.db.models import Q

from graph.models import Workspace


class CalendarConnection(models.Model):
    STATUS_CONNECTED = "connected"
    STATUS_NEEDS_REAUTH = "needs_reauth"
    STATUS_ERROR = "error"
    STATUS_DISCONNECTED = "disconnected"
    STATUS_CHOICES = [
        (STATUS_CONNECTED, "Connected"),
        (STATUS_NEEDS_REAUTH, "Reauthorization required"),
        (STATUS_ERROR, "Provider error"),
        (STATUS_DISCONNECTED, "Disconnected"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    workspace = models.OneToOneField(
        Workspace, on_delete=models.CASCADE, related_name="calendar_connection"
    )
    provider = models.CharField(max_length=16, default="google")
    provider_account_id = models.CharField(max_length=255)
    access_token_encrypted = models.TextField()
    refresh_token_encrypted = models.TextField()
    token_expires_at = models.DateTimeField(null=True, blank=True)
    granted_scopes = models.JSONField(default=list)
    status = models.CharField(max_length=24, choices=STATUS_CHOICES, default=STATUS_CONNECTED)
    last_successful_sync_at = models.DateTimeField(null=True, blank=True)
    last_error_code = models.CharField(max_length=48, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self) -> str:
        return f"{self.provider}:{self.workspace_id}:{self.status}"


class CalendarOAuthState(models.Model):
    """One-use OAuth state. Only digests of state and the browser-binding cookie are stored."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    workspace = models.ForeignKey(
        Workspace, on_delete=models.CASCADE, related_name="calendar_oauth_states"
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="calendar_oauth_states"
    )
    state_digest = models.CharField(max_length=64, unique=True)
    browser_cookie_digest = models.CharField(max_length=64)
    nonce_digest = models.CharField(max_length=64)
    code_verifier_encrypted = models.TextField()
    scopes = models.JSONField(default=list)
    expires_at = models.DateTimeField()
    consumed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [models.Index(fields=["workspace", "expires_at"], name="cal_oauth_ws_exp_idx")]


class ExternalCalendar(models.Model):
    SYNC_QUEUED = "queued"
    SYNCING = "syncing"
    SYNC_READY = "ready"
    SYNC_ERROR = "error"
    SYNC_STATES = [
        (SYNC_QUEUED, "Queued"),
        (SYNCING, "Syncing"),
        (SYNC_READY, "Ready"),
        (SYNC_ERROR, "Error"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    workspace = models.ForeignKey(
        Workspace, on_delete=models.CASCADE, related_name="external_calendars"
    )
    connection = models.ForeignKey(
        CalendarConnection, on_delete=models.CASCADE, related_name="calendars"
    )
    provider_calendar_id = models.CharField(max_length=512)
    summary = models.CharField(max_length=255, blank=True, default="")
    time_zone = models.CharField(max_length=64, blank=True, default="")
    access_role = models.CharField(max_length=24, blank=True, default="")
    selected = models.BooleanField(default=False)
    active = models.BooleanField(default=True)
    last_seen_at = models.DateTimeField(null=True, blank=True)
    sync_status = models.CharField(max_length=16, choices=SYNC_STATES, default=SYNC_QUEUED)
    last_sync_requested_at = models.DateTimeField(null=True, blank=True)
    last_error_code = models.CharField(max_length=48, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["connection", "provider_calendar_id"], name="cal_ext_calendar_conn_id_uniq"
            ),
        ]
        indexes = [
            models.Index(fields=["workspace", "selected", "active"], name="cal_ext_ws_selected_idx"),
        ]

    def __str__(self) -> str:
        return self.summary or self.provider_calendar_id


class CalendarSyncCursor(models.Model):
    external_calendar = models.OneToOneField(
        ExternalCalendar, on_delete=models.CASCADE, related_name="sync_cursor"
    )
    sync_token = models.TextField(blank=True, default="")
    page_token = models.TextField(blank=True, default="")
    full_sync = models.BooleanField(default=True)
    full_sync_run_id = models.UUIDField(null=True, blank=True)
    lease_until = models.DateTimeField(null=True, blank=True)
    last_synced_at = models.DateTimeField(null=True, blank=True)
    last_error_code = models.CharField(max_length=48, blank=True, default="")
    updated_at = models.DateTimeField(auto_now=True)


class ExternalEventShadow(models.Model):
    STATUS_ACTIVE = "active"
    STATUS_CANCELLED = "cancelled"
    STATUS_OUT_OF_HORIZON = "out_of_horizon"
    STATUS_CHOICES = [
        (STATUS_ACTIVE, "Active"),
        (STATUS_CANCELLED, "Cancelled"),
        (STATUS_OUT_OF_HORIZON, "Outside sync horizon"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    workspace = models.ForeignKey(
        Workspace, on_delete=models.CASCADE, related_name="external_event_shadows"
    )
    calendar = models.ForeignKey(
        ExternalCalendar, on_delete=models.CASCADE, related_name="event_shadows"
    )
    provider_event_id = models.CharField(max_length=512)
    provider_etag = models.CharField(max_length=255, blank=True, default="")
    start_at = models.DateTimeField(null=True, blank=True)
    end_at = models.DateTimeField(null=True, blank=True)
    all_day = models.BooleanField(default=False)
    busy = models.BooleanField(default=True)
    status = models.CharField(max_length=24, choices=STATUS_CHOICES, default=STATUS_ACTIVE)
    sync_run_id = models.UUIDField(null=True, blank=True)
    last_seen_at = models.DateTimeField()
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["calendar", "provider_event_id"], name="cal_shadow_cal_event_uniq"
            ),
            models.CheckConstraint(
                condition=(Q(start_at__isnull=True, end_at__isnull=True) | Q(end_at__gt=models.F("start_at"))),
                name="cal_shadow_positive_range",
            ),
        ]
        indexes = [
            models.Index(fields=["workspace", "status", "busy", "start_at"], name="cal_shadow_ws_busy_idx"),
            models.Index(fields=["calendar", "status", "start_at"], name="cal_shadow_cal_start_idx"),
        ]


class PlannerCalendar(models.Model):
    """The one secondary calendar Planner is allowed to write to for a workspace."""

    STATUS_CREATING = "creating"
    STATUS_CREATION_UNKNOWN = "creation_unknown"
    STATUS_READY = "ready"
    STATUS_ERROR = "error"
    STATUS_CHOICES = [
        (STATUS_CREATING, "Creating"),
        (STATUS_CREATION_UNKNOWN, "Creation outcome unknown"),
        (STATUS_READY, "Ready"),
        (STATUS_ERROR, "Unavailable"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    workspace = models.ForeignKey(
        Workspace, on_delete=models.CASCADE, related_name="planner_calendars"
    )
    connection = models.OneToOneField(
        CalendarConnection, on_delete=models.CASCADE, related_name="planner_calendar"
    )
    creation_marker = models.CharField(max_length=64, unique=True)
    provider_calendar_id = models.CharField(max_length=512, blank=True, default="")
    status = models.CharField(max_length=24, choices=STATUS_CHOICES, default=STATUS_CREATING)
    creation_attempted_at = models.DateTimeField(null=True, blank=True)
    mirror_enabled = models.BooleanField(default=False)
    sync_token = models.TextField(blank=True, default="")
    page_token = models.TextField(blank=True, default="")
    full_sync = models.BooleanField(default=True)
    lease_until = models.DateTimeField(null=True, blank=True)
    last_reconciled_at = models.DateTimeField(null=True, blank=True)
    last_error_code = models.CharField(max_length=48, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [
            models.Index(fields=["workspace", "status", "mirror_enabled"], name="cal_planner_ws_state_idx"),
        ]


class FocusBlockCalendarLink(models.Model):
    """A unique Planner-owned provider event link for one scheduled block."""

    STATUS_ACTIVE = "active"
    STATUS_EXTERNAL_DELETED = "external_deleted"
    STATUS_DISABLED = "disabled"
    STATUS_CHOICES = [
        (STATUS_ACTIVE, "Active"),
        (STATUS_EXTERNAL_DELETED, "Deleted externally"),
        (STATUS_DISABLED, "Disabled"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    workspace = models.ForeignKey(
        Workspace, on_delete=models.CASCADE, related_name="focus_block_calendar_links"
    )
    planner_calendar = models.ForeignKey(
        PlannerCalendar, on_delete=models.CASCADE, related_name="block_links"
    )
    focus_block = models.OneToOneField(
        "execution.FocusBlock", on_delete=models.PROTECT, related_name="calendar_link"
    )
    provider_event_id = models.CharField(max_length=128)
    provider_etag = models.CharField(max_length=255, blank=True, default="")
    provider_start_at = models.DateTimeField(null=True, blank=True)
    provider_end_at = models.DateTimeField(null=True, blank=True)
    synced_block_version = models.PositiveIntegerField(default=0)
    status = models.CharField(max_length=24, choices=STATUS_CHOICES, default=STATUS_ACTIVE)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["planner_calendar", "provider_event_id"],
                name="cal_block_link_event_uniq",
            ),
        ]
        indexes = [
            models.Index(fields=["workspace", "status"], name="cal_block_link_ws_status_idx"),
        ]


class CalendarWatchChannel(models.Model):
    """Webhook routing metadata; the random channel secret itself is never persisted."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    workspace = models.ForeignKey(
        Workspace, on_delete=models.CASCADE, related_name="calendar_watch_channels"
    )
    planner_calendar = models.ForeignKey(
        PlannerCalendar, on_delete=models.CASCADE, related_name="watch_channels"
    )
    channel_id = models.UUIDField(unique=True)
    channel_token_digest = models.CharField(max_length=64)
    resource_id = models.CharField(max_length=255, blank=True, default="")
    expires_at = models.DateTimeField(null=True, blank=True)
    active = models.BooleanField(default=True)
    last_message_number = models.PositiveBigIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=["planner_calendar", "active", "expires_at"], name="cal_watch_renew_idx"),
        ]


class CalendarReconciliationCase(models.Model):
    """Idempotent, privacy-minimized conflicts that need a person's decision."""

    STATUS_OPEN = "open"
    STATUS_RESOLVED = "resolved"
    STATUS_CHOICES = [(STATUS_OPEN, "Open"), (STATUS_RESOLVED, "Resolved")]
    KIND_SIMULTANEOUS_EDIT = "simultaneous_edit"
    KIND_EXTERNAL_DELETION = "external_deletion"
    KIND_AMBIGUOUS_LINK = "ambiguous_link"
    KIND_CHOICES = [
        (KIND_SIMULTANEOUS_EDIT, "Simultaneous edit"),
        (KIND_EXTERNAL_DELETION, "External deletion"),
        (KIND_AMBIGUOUS_LINK, "Ambiguous link"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    workspace = models.ForeignKey(
        Workspace, on_delete=models.CASCADE, related_name="calendar_reconciliation_cases"
    )
    planner_calendar = models.ForeignKey(
        PlannerCalendar, on_delete=models.CASCADE, related_name="reconciliation_cases"
    )
    link = models.ForeignKey(
        FocusBlockCalendarLink, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="reconciliation_cases",
    )
    focus_block = models.ForeignKey(
        "execution.FocusBlock", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="calendar_reconciliation_cases",
    )
    external_event_id = models.CharField(max_length=128, blank=True, default="")
    case_key = models.CharField(max_length=64)
    kind = models.CharField(max_length=32, choices=KIND_CHOICES)
    local_start_at = models.DateTimeField(null=True, blank=True)
    local_end_at = models.DateTimeField(null=True, blank=True)
    external_start_at = models.DateTimeField(null=True, blank=True)
    external_end_at = models.DateTimeField(null=True, blank=True)
    local_block_version = models.PositiveIntegerField(default=0)
    external_etag = models.CharField(max_length=255, blank=True, default="")
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=STATUS_OPEN)
    resolution = models.CharField(max_length=24, blank=True, default="")
    resolved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="calendar_reconciliation_resolutions",
    )
    resolved_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["workspace", "case_key"], name="cal_reconcile_ws_key_uniq"
            ),
        ]
        indexes = [
            models.Index(fields=["workspace", "status", "created_at"], name="cal_recon_open_idx"),
        ]
