import json
import uuid
import time

from django.conf import settings


def _context_overflow(error):
    if getattr(error, "status", None) not in {400, 413, 422}:
        return False
    body = json.dumps(getattr(error, "body", {}), ensure_ascii=False).lower()
    return any(code in body for code in ("context_length_exceeded", "context_too_long", "maximum context length", "token limit exceeded", "context length limit"))


def _receipt(response=None, error=None, elapsed_ms=None):
    from ai.runtime import current_usage_scope
    from billing.ai_usage import record_usage_event

    scope = current_usage_scope()
    if scope is None:
        return
    usage = getattr(response, "usage", None)
    if usage is not None and not isinstance(usage, dict):
        usage = {key: getattr(usage, key, None) for key in ("input_tokens", "output_tokens")}
    status = getattr(error, "status", None)
    record_usage_event(
        user=scope.user, workspace=scope.workspace, provider="typesafe", service="jev",
        model=str(getattr(response, "model", "") or settings.TYPESAFE_MODEL), requested_model=settings.TYPESAFE_MODEL,
        request_id=f"jev:{uuid.uuid4()}", decision_key=scope.decision_key, correlation_id=scope.correlation_id,
        usage=usage, status="failed" if error else "complete", error_code=f"http_{status}" if status else "provider_error" if error else "", call_duration_ms=elapsed_ms,
    )


def evaluate_state(state, questions, *, long_context=None):
    from typesafe_sdk import RetryPolicy, TypeSafeClient

    def invoke(use_long_context):
        from ai.runtime import check_provider_guard
        check_provider_guard()
        started = time.perf_counter()
        kwargs = {
            "api_key": settings.TYPESAFE_API_KEY, "model": settings.TYPESAFE_MODEL,
            "retry": RetryPolicy(max_retries=0), "timeout": settings.TYPESAFE_TIMEOUT_SECONDS,
        }
        if use_long_context:
            kwargs["headers"] = {"TypeSafe-Danger-Zone-Long-Context": "true"}
        try:
            with TypeSafeClient(**kwargs) as client:
                response = client.system_one(
                    state=state, questions=questions, model=settings.TYPESAFE_MODEL,
                    retry=RetryPolicy(max_retries=0), timeout=settings.TYPESAFE_TIMEOUT_SECONDS,
                )
        except Exception as error:
            _receipt(error=error, elapsed_ms=round((time.perf_counter() - started) * 1000))
            raise
        _receipt(response=response, elapsed_ms=round((time.perf_counter() - started) * 1000))
        return response

    try:
        return invoke(False)
    except Exception as error:
        allowed = settings.TYPESAFE_LONG_CONTEXT if long_context is None else bool(long_context)
        if not allowed or not _context_overflow(error):
            raise
        return invoke(True)
