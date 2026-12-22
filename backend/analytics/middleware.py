import json
import logging
import time
import uuid

from .context import get_workspace_id, reset_workspace_id, set_workspace_id

logger = logging.getLogger("workgraph.request")


class RequestTelemetryMiddleware:
    """Emit structured request metadata without bodies, tokens, or user content."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request_id = uuid.uuid4().hex
        request.workgraph_request_id = request_id
        started = time.perf_counter()
        workspace_token = set_workspace_id(None)
        try:
            try:
                response = self.get_response(request)
            except Exception:
                self._log(request, request_id, 500, "server_error", started)
                raise

            response["X-Request-ID"] = request_id
            status_code = response.status_code
            data = getattr(response, "data", None)
            code = data.get("code") if isinstance(data, dict) else None
            if not isinstance(code, str):
                code = "http_error" if status_code >= 400 else ""
            self._log(request, request_id, status_code, code, started)
            return response
        finally:
            reset_workspace_id(workspace_token)

    @staticmethod
    def _log(request, request_id, status_code, error_code, started):
        match = getattr(request, "resolver_match", None)
        route = getattr(match, "route", "unmatched") or "unmatched"
        principal = getattr(request, "_workgraph_user", None)
        record = {
            "request_id": request_id,
            "method": request.method,
            "route": route,
            "user_id": getattr(principal, "pk", None),
            "workspace_id": get_workspace_id(),
            "status": status_code,
            "error_code": error_code,
            "duration_ms": round((time.perf_counter() - started) * 1000, 2),
        }
        message = json.dumps(record, sort_keys=True, separators=(",", ":"))
        if status_code >= 500:
            logger.error(message)
        elif status_code >= 400:
            logger.warning(message)
        else:
            logger.info(message)
