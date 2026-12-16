"""Request ID, organization ID and one log line per request (REQ-OBS-001); 5xx counting for the alert (REQ-OBS-003)."""

import logging
import time

from django.conf import settings

from . import alerts
from .logs import new_request_id, organization_id_var, request_id_var, valid_request_id

logger = logging.getLogger("monitoring.requests")

# Not logged or counted: the platform's health check and the uptime monitor call /healthz every few minutes, and
# static files are served by WhiteNoise without touching the app.
QUIET_PREFIXES = ("/healthz",)


class RequestLogMiddleware:
    """First in MIDDLEWARE, so it sees every request and the final status code.

    Gives each request an ID (the caller's X-Request-Id if it looks like one), returns it as `X-Request-Id`, tags
    every log line written while the request runs with it, and writes one line when the request ends. That line names
    the URL pattern, not the path, because some paths carry secrets (invitation links) and the query string can
    carry search terms (REQ-SEC-007).
    """

    def __init__(self, get_response):
        self.get_response = get_response
        self.quiet_prefixes = (*QUIET_PREFIXES, "/" + settings.STATIC_URL.lstrip("/"))

    def __call__(self, request):
        incoming = request.headers.get("X-Request-Id", "")
        request.request_id = incoming if valid_request_id(incoming) else new_request_id()
        request_token = request_id_var.set(request.request_id)
        organization_token = organization_id_var.set(None)
        started = time.monotonic()
        try:
            response = self.get_response(request)
            response["X-Request-Id"] = request.request_id
            if not request.path.startswith(self.quiet_prefixes):
                self.log_request(request, response, started)
                alerts.record_response(response.status_code)
            return response
        finally:
            # Threads serve many requests one after the other; nothing may carry over to the next one.
            organization_id_var.reset(organization_token)
            request_id_var.reset(request_token)

    def log_request(self, request, response, started):
        match = getattr(request, "resolver_match", None)
        route = match.route if match else None
        duration_ms = round((time.monotonic() - started) * 1000)
        logger.info(
            "%s %s %s %s ms",
            request.method,
            route or "(no route)",
            response.status_code,
            duration_ms,
            extra={"method": request.method, "route": route, "status": response.status_code, "durationMs": duration_ms},
        )


class OrganizationLogMiddleware:
    """After authentication by session or Bearer token: tag the request's log lines with the user's organization."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated:
            organization_id_var.set(user.organization_id)
        return self.get_response(request)
