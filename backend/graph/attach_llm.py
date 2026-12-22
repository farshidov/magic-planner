"""OpenAI JSON completion for attach drafts. Key stays on the server."""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from dataclasses import dataclass

from django.conf import settings

RESPONSES_URL = "https://api.openai.com/v1/responses"
CHAT_URL = "https://api.openai.com/v1/chat/completions"


from ai.quota import AI_UNAVAILABLE_FA, clear_quota_exhausted, is_quota_error, report_quota_exhausted

class AttachLLMError(Exception):
    def __init__(self, detail: str, status: int = 502, *, unsupported_schema=False, unsupported_reasoning_effort=False, endpoint_not_supported=False, ai_unavailable=False):
        super().__init__(detail)
        self.ai_unavailable = ai_unavailable
        self.detail = detail
        self.status = status
        self.unsupported_schema = unsupported_schema
        self.unsupported_reasoning_effort = unsupported_reasoning_effort
        self.endpoint_not_supported = endpoint_not_supported


@dataclass(frozen=True)
class ProviderResult:
    text: str
    model: str
    request_id: str
    usage: dict | None
    ledger_recorded: bool = False


def normalize_openai_usage(usage: dict | None) -> dict | None:
    if not isinstance(usage, dict):
        return None
    input_details = usage.get("input_tokens_details") or usage.get("prompt_tokens_details") or {}
    output_details = usage.get("output_tokens_details") or usage.get("completion_tokens_details") or {}
    input_tokens = usage.get("input_tokens", usage.get("prompt_tokens"))
    output_tokens = usage.get("output_tokens", usage.get("completion_tokens"))
    result = {}
    for target, details, source in (("reasoning_tokens", output_details, "reasoning_tokens"), ("cached_input_tokens", input_details, "cached_tokens"), ("cache_write_tokens", input_details, "cache_write_tokens")):
        if details.get(source) is not None:
            result[target] = int(details[source])
    if input_tokens is not None:
        result["input_tokens"] = int(input_tokens)
    if output_tokens is not None:
        result["output_tokens"] = int(output_tokens)
    if usage.get("total_tokens") is not None:
        result["total_tokens"] = int(usage["total_tokens"])
    elif input_tokens is not None and output_tokens is not None:
        result["total_tokens"] = int(input_tokens) + int(output_tokens)
    return result


def _post(url: str, payload: dict, api_key: str, timeout: int = 90) -> dict:
    raw = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=raw,
        method="POST",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        clear_quota_exhausted()
        return data
    except urllib.error.HTTPError as exc:
        raw_error = exc.read().decode("utf-8", errors="replace")
        if is_quota_error(exc.code, raw_error):
            report_quota_exhausted("llm")
            raise AttachLLMError(AI_UNAVAILABLE_FA, status=503, ai_unavailable=True) from exc
        try:
            error = json.loads(raw_error).get("error", {})
            message = str(error.get("message", "")).lower()
            parameter = str(error.get("param", "")).lower()
            code = str(error.get("code", "")).lower()
        except (ValueError, AttributeError):
            message, parameter, code = "", "", ""
        unsupported = any(term in message for term in ("unsupported", "not supported", "unknown parameter", "unrecognized request argument"))
        raise AttachLLMError("خطای درخواست مدل.", status=exc.code,
                             unsupported_schema=unsupported and bool(parameter),
                             unsupported_reasoning_effort=unsupported and parameter == "reasoning_effort",
                             endpoint_not_supported=code in {"endpoint_not_found", "unknown_url"} or
                             any(term in message for term in ("unknown endpoint", "unknown url", "invalid url"))) from exc
    except urllib.error.URLError as exc:
        raise AttachLLMError("ارتباط با مدل برقرار نشد.", status=502) from exc
    except (TimeoutError, ValueError, UnicodeError) as exc:
        raise AttachLLMError("پاسخ مدل نامعتبر یا نامشخص بود.", status=502) from exc


def _extract_text(data: dict) -> str:
    if isinstance(data.get("output_text"), str) and data["output_text"].strip():
        return data["output_text"]
    chunks: list[str] = []
    for item in data.get("output") or []:
        if not isinstance(item, dict):
            continue
        for part in item.get("content") or []:
            if isinstance(part, dict) and isinstance(part.get("text"), str):
                chunks.append(part["text"])
    if chunks:
        return "\n".join(chunks)
    choices = data.get("choices") or []
    if choices:
        msg = (choices[0] or {}).get("message") or {}
        content = msg.get("content")
        if isinstance(content, str):
            return content
    raise AttachLLMError("پاسخ مدل خالی بود.", status=502)


def complete_json_result(*, model: str, effort: str, messages: list[dict], timeout: int = 90) -> ProviderResult:
    """Return model output with a receipt for each attempted provider call."""
    from ai.runtime import check_provider_guard, record_provider_receipt

    key = getattr(settings, "OPENAI_API_KEY", "") or ""
    if not key:
        raise AttachLLMError("کلید مدل روی سرور نیست.", status=503)

    responses_body = {
        "model": model,
        "reasoning": {"effort": effort},
        "input": [{"role": m["role"], "content": m["content"]} for m in messages],
        "text": {"format": {"type": "json_object"}},
        "max_output_tokens": 6000,
    }
    def invoke(url, body):
        check_provider_guard()
        started = time.perf_counter()
        try:
            data = _post(url, body, key, timeout=timeout)
        except Exception as exc:
            status_code = exc.status if isinstance(exc, AttachLLMError) else 502
            record_provider_receipt(model=model, requested_model=model, status="failed",
                                    error_code=f"http_{status_code}" if status_code != 502 else "provider_error", call_duration_ms=round((time.perf_counter() - started) * 1000))
            raise
        if not isinstance(data, dict):
            record_provider_receipt(model=model, requested_model=model, status="failed", error_code="invalid_response")
            raise AttachLLMError("پاسخ مدل نامعتبر بود.")
        actual_model = str(data.get("model") or model)
        request_id = str(data.get("id") or "")
        try:
            usage = normalize_openai_usage(data.get("usage"))
        except (ValueError, TypeError, AttributeError, OverflowError):
            usage = None
        recorded = record_provider_receipt(model=actual_model, requested_model=model,
                                           request_id=request_id, usage=usage, call_duration_ms=round((time.perf_counter() - started) * 1000))
        return ProviderResult(text=_extract_text(data), model=actual_model, request_id=request_id,
                              usage=usage, ledger_recorded=recorded)

    try:
        return invoke(RESPONSES_URL, responses_body)
    except AttachLLMError as exc:
        if not ((exc.status == 404 and exc.endpoint_not_supported) or
                (exc.status in (400, 422) and exc.unsupported_schema)):
            raise

    chat_body = {
        "model": model,
        "messages": messages,
        "response_format": {"type": "json_object"},
        "max_completion_tokens": 6000,
        "reasoning_effort": effort,
    }
    try:
        return invoke(CHAT_URL, chat_body)
    except AttachLLMError as exc:
        if exc.status not in (400, 422) or not exc.unsupported_reasoning_effort:
            raise
        chat_body.pop("reasoning_effort", None)
        return invoke(CHAT_URL, chat_body)


def complete_json(*, model: str, effort: str, messages: list[dict], return_result: bool = False):
    result = complete_json_result(model=model, effort=effort, messages=messages)
    return result if return_result else result.text
