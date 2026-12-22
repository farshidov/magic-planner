"""Strict Responses API adapter used by personal-context workflows."""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from dataclasses import dataclass

from django.conf import settings

RESPONSES_URL = "https://api.openai.com/v1/responses"
ALLOWED_EFFORTS = frozenset({"low", "medium", "high"})
MAX_OUTPUT_TOKENS = 12_000


from ai.quota import AI_UNAVAILABLE_CODE, clear_quota_exhausted, is_quota_error, report_quota_exhausted

class PersonalProviderError(Exception):
    def __init__(self, code: str, *, status: int = 502):
        super().__init__(code)
        self.code = code
        self.status = status


@dataclass(frozen=True)
class PersonalProviderResult:
    json: dict
    model: str
    request_id: str
    usage: dict
    ledger_recorded: bool


def _post(payload: dict, api_key: str, timeout: int) -> dict:
    request = urllib.request.Request(
        RESPONSES_URL,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        method="POST",
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read().decode("utf-8")
        result = json.loads(body)
        if not isinstance(result, dict):
            raise PersonalProviderError("invalid_response")
        clear_quota_exhausted()
        return result
    except urllib.error.HTTPError as exc:
        if is_quota_error(exc.code, exc.read()):
            report_quota_exhausted("assistant")
            raise PersonalProviderError(AI_UNAVAILABLE_CODE, status=503) from exc
        raise PersonalProviderError("provider_rejected_request", status=exc.code) from exc
    except urllib.error.URLError as exc:
        raise PersonalProviderError("provider_unavailable") from exc
    except (TimeoutError, UnicodeError, ValueError) as exc:
        raise PersonalProviderError("provider_delivery_unknown") from exc


def _response_text(data: dict) -> str:
    text = data.get("output_text")
    if isinstance(text, str) and text.strip():
        return text
    pieces = []
    for item in data.get("output") or []:
        if not isinstance(item, dict):
            continue
        for content in item.get("content") or []:
            if isinstance(content, dict) and isinstance(content.get("text"), str):
                pieces.append(content["text"])
    if pieces:
        return "\n".join(pieces)
    raise PersonalProviderError("invalid_response")


def _normalized_usage(usage) -> dict:
    if not isinstance(usage, dict):
        return {}
    result = {}
    for key in ("input_tokens", "output_tokens", "total_tokens"):
        value = usage.get(key)
        if isinstance(value, int) and value >= 0:
            result[key] = value
    details = usage.get("output_tokens_details")
    if isinstance(details, dict) and isinstance(details.get("reasoning_tokens"), int):
        result["reasoning_tokens"] = max(0, details["reasoning_tokens"])
    return result


def complete_personal_json(*, model: str, effort: str, instructions: str, payload: dict,
                           schema: dict, timeout: int = 90,
                           max_output_tokens: int = 6_000) -> PersonalProviderResult:
    """Make one strict Responses call. Effort is never silently removed or downgraded."""
    from ai.runtime import check_provider_guard, record_provider_receipt

    if effort not in ALLOWED_EFFORTS:
        raise ValueError("unsupported_reasoning_effort")
    if not isinstance(schema, dict) or schema.get("type") != "object":
        raise ValueError("schema_must_be_object")
    api_key = getattr(settings, "OPENAI_API_KEY", "") or ""
    if not api_key:
        raise PersonalProviderError("provider_unavailable", status=503)
    request_payload = {
        "model": model,
        "reasoning": {"effort": effort},
        "instructions": instructions,
        "input": [{"role": "user", "content": json.dumps(payload, ensure_ascii=False)}],
        "text": {"format": {"type": "json_schema", "name": "personal_context_result",
                              "strict": True, "schema": schema}},
        "max_output_tokens": min(MAX_OUTPUT_TOKENS, max(1, int(max_output_tokens))),
    }
    from ai.runtime import current_usage_scope
    scope = current_usage_scope()
    started = time.perf_counter()
    check_provider_guard()
    try:
        data = _post(request_payload, api_key, timeout)
    except PersonalProviderError as exc:
        record_provider_receipt(model=model, requested_model=model, status="failed",
                                error_code=exc.code, call_duration_ms=round((time.perf_counter() - started) * 1000))
        raise
    except Exception as exc:
        record_provider_receipt(model=model, requested_model=model, status="failed",
                                error_code="provider_error", call_duration_ms=round((time.perf_counter() - started) * 1000))
        raise PersonalProviderError("provider_delivery_unknown") from exc

    actual_model = str(data.get("model") or model)
    request_id = str(data.get("id") or "")
    usage = _normalized_usage(data.get("usage"))
    try:
        parsed = json.loads(_response_text(data))
        if not isinstance(parsed, dict):
            raise ValueError("response_not_object")
    except (PersonalProviderError, ValueError, TypeError) as exc:
        record_provider_receipt(model=actual_model, requested_model=model, request_id=request_id,
                                usage=usage, status="failed", error_code="invalid_response",
                                call_duration_ms=round((time.perf_counter() - started) * 1000))
        raise PersonalProviderError("invalid_response") from exc
    recorded = record_provider_receipt(
        model=actual_model, requested_model=model, request_id=request_id, usage=usage,
        call_duration_ms=round((time.perf_counter() - started) * 1000),
    )
    return PersonalProviderResult(parsed, actual_model, request_id, usage, bool(recorded or scope is None))
