from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass


@dataclass(frozen=True)
class UsageScope:
    workspace: object
    user: object
    decision_key: str
    correlation_id: str


_scope = ContextVar("ai_usage_scope", default=None)
_provider_guard = ContextVar("ai_provider_guard", default=None)


@contextmanager
def provider_guard(guard):
    token = _provider_guard.set(guard)
    try:
        yield
    finally:
        _provider_guard.reset(token)


def check_provider_guard():
    guard = _provider_guard.get()
    if guard is not None:
        guard()


def current_usage_scope():
    return _scope.get()


@contextmanager
def usage_scope(workspace, user=None, decision_key="", correlation_id=""):
    token = _scope.set(UsageScope(workspace, user or workspace.owner, decision_key, correlation_id))
    try:
        yield
    finally:
        _scope.reset(token)


def record_provider_receipt(*, model, requested_model, request_id="", usage=None, status="complete", error_code="", call_duration_ms=None):
    scope = _scope.get()
    if scope is None:
        return False
    from billing.ai_usage import record_usage_event

    record_usage_event(user=scope.user, workspace=scope.workspace, provider="openai", service="llm",
                       model=model, requested_model=requested_model, request_id=request_id,
                       decision_key=scope.decision_key, correlation_id=scope.correlation_id,
                       usage=usage, status=status, error_code=error_code, call_duration_ms=call_duration_ms)
    return True
