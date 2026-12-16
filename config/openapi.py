"""GET /api/v1/openapi.json: the API description, published with the service (REQ-INT-015, SCRUM-47).

The file is docs/openapi.json in the repository, so the description is reviewed and versioned with the code;
tests/test_openapi.py fails when a route under /api/ is missing from it. Like every endpoint except health, it
needs an API token or a logged-in session (REQ-INT-011); a bad token gets 401 INVALID_TOKEN from the middleware.
"""

import json
from functools import cache

from django.conf import settings
from django.http import JsonResponse
from django.utils.translation import gettext as _

from checks.views import api_error

OPENAPI_FILE = settings.BASE_DIR / "docs" / "openapi.json"


@cache
def description():
    return json.loads(OPENAPI_FILE.read_text(encoding="utf-8"))


def openapi(request):
    if request.method not in ("GET", "HEAD"):
        response = api_error(405, "METHOD_NOT_ALLOWED", _("Use %(methods)s for this address.") % {"methods": "GET"})
        response["Allow"] = "GET"
        return response
    if not request.user.is_authenticated:
        return api_error(401, "NOT_AUTHENTICATED", _("Log in to use the API."))
    return JsonResponse(description(), json_dumps_params={"ensure_ascii": False})
