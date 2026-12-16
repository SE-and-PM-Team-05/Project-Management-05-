import logging

from accounts.api_auth import bearer_value
from accounts.middleware import API_PREFIX
from accounts.models import ApiToken

from . import log

logger = logging.getLogger(__name__)

# The public health check (REQ-OBS-002) is not a request of any organization or user, and anyone may call it as often
# as they like; auditing it would let them fill the audit log (review of SCRUM-37).
NOT_AUDITED = ("/api/v1/health",)


class ApiAuditMiddleware:
    """Record every call under /api/ in the audit log, including rejected ones (REQ-FUNC-061).

    Sits before accounts.middleware.ApiTokenMiddleware, so it also sees that middleware's 401 answers, and after it
    has run, request.user is the token's owner. A token that no longer works (revoked, expired) is still looked up
    by its hash, so the call shows up in its owner's organization. A failure to write the entry is logged and does
    not change the answer the client gets.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if request.path.startswith(API_PREFIX) and request.path not in NOT_AUDITED:
            try:
                log.record_api_request(request, response, token=self.sent_token(request))
            except Exception:
                logger.exception("Could not write the audit entry of an API request")
        return response

    @staticmethod
    def sent_token(request):
        token = getattr(request, "api_token", None)
        if token is not None:
            return token
        value = bearer_value(request.headers.get("Authorization", ""))
        if not value:
            return None
        return ApiToken.objects.select_related("user").filter(token_hash=ApiToken.hash_value(value)).first()
