"""Helpers for transactional, workspace-scoped mutation retries."""

import hashlib
import json

from django.utils import timezone
from rest_framework.response import Response

from .models import IdempotencyRecord, Workspace

IDEMPOTENCY_CONFLICT = {
    "detail": "این کلید قبلاً برای درخواست دیگری استفاده شده است.",
    "code": "idempotency_key_reused",
}


def request_fingerprint(payload: object) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def replay_or_lock(workspace: Workspace, operation: str, key: str, payload: object) -> tuple[str, Response | None]:
    """Lock the workspace and replay or reject a prior request with this key.

    Call inside ``transaction.atomic()``. The workspace row serializes first use
    of a key before the unique record is inserted, including across processes.
    """
    fingerprint = request_fingerprint(payload)
    if not key:
        return fingerprint, None

    Workspace.objects.select_for_update().get(pk=workspace.pk)
    record = IdempotencyRecord.objects.filter(
        workspace=workspace, operation=operation, key=key
    ).first()
    if record is None:
        return fingerprint, None
    if record.request_hash != fingerprint:
        return fingerprint, Response(IDEMPOTENCY_CONFLICT, status=409)
    if record.completed_at is None or record.response_status is None:
        return fingerprint, Response(
            {"detail": "درخواست همسان هنوز کامل نشده است.", "code": "idempotency_in_progress"},
            status=409,
        )
    return fingerprint, Response(record.response_payload, status=record.response_status)


def remember_response(
    workspace: Workspace,
    operation: str,
    key: str,
    fingerprint: str,
    response: Response,
) -> Response:
    """Persist a successful response in the current mutation transaction."""
    if not key or response.status_code >= 400:
        return response
    IdempotencyRecord.objects.create(
        workspace=workspace,
        operation=operation,
        key=key,
        request_hash=fingerprint,
        response_status=response.status_code,
        response_payload=response.data,
        completed_at=timezone.now(),
    )
    return response
