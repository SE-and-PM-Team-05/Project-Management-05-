"""SCRUM-47: the API description docs/openapi.json covers every route under /api/ and is served with the API."""

import json
import re

from django.conf import settings
from django.urls import URLPattern, URLResolver, get_resolver

from accounts.models import ApiToken
from tests.test_checks_api import make_user

URL = "/api/v1/openapi.json"
SPEC = json.loads((settings.BASE_DIR / "docs" / "openapi.json").read_text(encoding="utf-8"))
METHODS = {"get", "post", "put", "patch", "delete"}


def api_routes(patterns=None, prefix=""):
    """Every URL pattern under /api/, written like an OpenAPI path: `<uuid:request_id>` → `{}`."""
    routes = []
    for entry in get_resolver().url_patterns if patterns is None else patterns:
        route = prefix + str(entry.pattern)
        if isinstance(entry, URLResolver):
            routes += api_routes(entry.url_patterns, route)
        elif isinstance(entry, URLPattern) and route.startswith("api/"):
            routes.append("/" + re.sub(r"<[^>]+>", "{}", route))
    return routes


def documented(path):
    return re.sub(r"\{[^}]+\}", "{}", path)


def refs(node):
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "$ref":
                yield value
            else:
                yield from refs(value)
    elif isinstance(node, list):
        for value in node:
            yield from refs(value)


def test_req_int_015_every_api_route_is_described():
    """REQ-INT-015: every route under /api/ is in docs/openapi.json, and nothing there that doesn't exist."""
    assert sorted(api_routes()) == sorted(documented(path) for path in SPEC["paths"])


def test_req_int_015_every_operation_has_responses_and_every_ref_resolves():
    """REQ-INT-015: each route has its input and response; every $ref points to a component that exists."""
    assert SPEC["openapi"].startswith("3.1")
    for path, item in SPEC["paths"].items():
        operations = {method: item[method] for method in METHODS & item.keys()}
        assert operations, path
        for method, operation in operations.items():
            assert any(code.startswith("2") for code in operation["responses"]), f"{method} {path}"
            if method in ("post", "put", "patch"):
                assert "requestBody" in operation, f"{method} {path}"
    for ref in refs(SPEC):
        section, name = ref.removeprefix("#/components/").split("/")
        assert name in SPEC["components"][section], ref


def test_req_int_011_every_route_except_health_documents_401():
    """REQ-INT-011: every route except health needs a token or login, so each documents 401."""
    for path, item in SPEC["paths"].items():
        for method in METHODS & item.keys():
            if path != "/api/v1/health":
                assert "401" in item[method]["responses"], f"{method} {path}"


def test_req_int_015_check_names_match_the_registry():
    """REQ-INT-015: the check names in the description are the registered checks."""
    from checks.sources import ADAPTERS

    registered = [name for adapter in ADAPTERS for name in adapter.checks]
    parameter = next(p for p in SPEC["paths"]["/api/v1/checks"]["get"]["parameters"] if p["name"] == "check")
    assert parameter["schema"]["enum"] == registered


def test_req_int_011_description_needs_a_login(client, db):
    """REQ-INT-011: without a token or login the description is 401 NOT_AUTHENTICATED."""
    response = client.get(URL)
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "NOT_AUTHENTICATED"


def test_req_int_015_description_is_served_with_a_token_or_session(client, db):
    """REQ-INT-015: the service publishes docs/openapi.json at /api/v1/openapi.json, with a token or a session."""
    user = make_user()
    _, value = ApiToken.issue(user, "Docs", created_by=user)
    assert client.get(URL, HTTP_AUTHORIZATION=f"Bearer {value}").json() == SPEC
    client.force_login(user)
    assert client.get(URL).json() == SPEC
    assert client.post(URL).status_code == 405
