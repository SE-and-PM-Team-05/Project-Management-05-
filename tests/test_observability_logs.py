"""Structured JSON logs with request ID and organization ID, without secrets (REQ-OBS-001, REQ-SEC-007)."""

import io
import json
import logging
import os
import sys
from unittest import mock

import pytest
from django.utils import timezone

from accounts.models import ApiToken, Organization, User
from checks.results import TRUE, utc_now
from checks.sources.base import SourceAdapter
from monitoring.logs import JsonFormatter, log_context, redact

URL = "/api/v1/checks"


@pytest.fixture
def log_lines():
    """Every line the app logs during the test, formatted by the production formatter at the moment it is written."""
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.addHandler(handler)
    previous_level = root.level
    root.setLevel(logging.INFO)
    yield lambda: [json.loads(line) for line in stream.getvalue().splitlines()]
    root.removeHandler(handler)
    root.setLevel(previous_level)


class LoggingSource(SourceAdapter):
    """Writes a log line from its source thread, like a real adapter's retry warning."""

    source = "LOGGING"
    checks = ("loggingCheck",)

    def run(self, partner, deadline):
        logging.getLogger("checks.sources.test").warning("source attempt 1 failed: TIMEOUT")
        return [self.result("loggingCheck", TRUE, utc_now())]


@pytest.fixture
def token_user(db):
    org = Organization.objects.create(
        name="Beispiel Bau GmbH", address="Hauptstraße 1", vat_number="ATU99999999", is_verified=True,
        terms_accepted_at=timezone.now(),
    )  # fmt: skip
    user = User.objects.create_user(email="anna@beispielbau.at", password="x", organization=org, is_request_user=True)
    _, value = ApiToken.issue(user, "ERP prod", created_by=user)
    return user, value


def post_check(client, token, **headers):
    return client.post(
        URL,
        {"vatNumber": "ATU12345678"},
        content_type="application/json",
        headers={"Authorization": f"Bearer {token}", **headers},
    )


def test_every_line_of_a_request_has_its_request_id_and_organization(client, token_user, log_lines):
    """REQ-OBS-001: the access line and a line from a source thread carry the request ID and the organization ID."""
    user, token = token_user
    with mock.patch("checks.runner.ADAPTERS", [LoggingSource()]):
        response = post_check(client, token)

    assert response.status_code == 200
    request_id = response["X-Request-Id"]
    lines = log_lines()
    source_line = next(line for line in lines if line["message"] == "source attempt 1 failed: TIMEOUT")
    access_line = next(line for line in lines if line["logger"] == "monitoring.requests")
    for line in (source_line, access_line):
        assert line["requestId"] == request_id
        assert line["organizationId"] == user.organization_id
        assert line["timestamp"].endswith("Z")
        assert line["level"] in ("INFO", "WARNING")
    assert (access_line["method"], access_line["route"], access_line["status"]) == ("POST", "api/v1/checks", 200)
    assert isinstance(access_line["durationMs"], int)


def test_every_response_returns_a_request_id(client, db):
    """REQ-OBS-001: also anonymous pages and errors answer with X-Request-Id."""
    first = client.get("/")
    second = client.get("/does-not-exist/")
    assert len(first["X-Request-Id"]) == 32
    assert second.status_code == 404
    assert second["X-Request-Id"] != first["X-Request-Id"]


@pytest.mark.parametrize(
    ("sent", "reused"),
    [("erp-4711-abcdef", True), ("short", False), ("has spaces in it", False), ("x" * 65, False)],
)
def test_a_callers_request_id_is_reused_only_if_it_looks_like_one(client, db, sent, reused):
    """REQ-OBS-001: an ID the caller sends is kept, so a customer can match our log to theirs; anything else is
    replaced, so callers can't write arbitrary text into the log."""
    response = client.get("/", headers={"X-Request-Id": sent})
    assert (response["X-Request-Id"] == sent) is reused


def test_lines_outside_a_request_have_no_ids(log_lines):
    """REQ-OBS-001: the fields are there but empty, e.g. at start-up."""
    logging.getLogger("test").info("starting")
    assert log_lines()[-1] | {"timestamp": None} == {
        "timestamp": None,
        "level": "INFO",
        "logger": "test",
        "message": "starting",
        "requestId": None,
        "organizationId": None,
    }


def test_log_context_tags_a_sync_run(log_lines):
    """REQ-OBS-001: the sync job gives all lines of one run the same ID."""
    with log_context(request_id="sync-abc123"):
        logging.getLogger("checks.sync").error("BMF sync failed")
    assert log_lines()[-1]["requestId"] == "sync-abc123"


def test_the_request_line_names_the_url_pattern_not_the_path(client, db, log_lines):
    """REQ-SEC-007, REQ-OBS-001: an invitation link carries its token in the path; the log shows only the pattern."""
    client.get("/team/accept/secret-invitation-token-123/")
    text = json.dumps(log_lines())
    assert "secret-invitation-token-123" not in text
    access_line = next(line for line in log_lines() if line["logger"] == "monitoring.requests")
    assert access_line["route"] == "team/accept/<str:token>/"


def test_healthz_is_not_logged(client, log_lines):
    """REQ-OBS-001: the uptime monitor's probe every few minutes would only add noise."""
    client.get("/healthz")
    assert not [line for line in log_lines() if line["logger"] == "monitoring.requests"]


@pytest.mark.parametrize(
    ("text", "secret"),
    [
        ("token bpc_q3V9xL0aAbCdEfGhIjKlMnOp used", "q3V9xL0aAbCdEfGhIjKlMnOp"),
        ("Authorization: Bearer abc.def-ghi_jkl", "abc.def-ghi_jkl"),
        ("GET https://example.com/api?apikey=XYZ123&q=1", "XYZ123"),
        ("password=hunter2!", "hunter2!"),
        ("<ns:Apikey>gisa-key-value</ns:Apikey>", "gisa-key-value"),
        ("could not connect to postgres://app:s3cret@db.example.com/bpc", "s3cret"),
        ("Not Found: /team/accept/AbC123xyz/", "AbC123xyz"),
    ],
)
def test_secrets_are_removed(text, secret):
    """REQ-SEC-007: tokens, keys and passwords never reach the log, whatever the code passes in."""
    assert secret not in redact(text)
    assert "[REDACTED]" in redact(text)


def test_configured_secret_values_are_removed_anywhere():
    """REQ-SEC-007: the value of an operator credential is removed even without a key=value around it."""
    with mock.patch.dict(os.environ, {"GISA_API_KEY": "the-real-gisa-key-1234"}):
        formatter = JsonFormatter()
    record = logging.LogRecord("t", logging.ERROR, "", 0, "GISA rejected the-real-gisa-key-1234", (), None)
    assert "the-real-gisa-key-1234" not in formatter.format(record)


def test_exceptions_and_extra_fields_are_redacted_too():
    """REQ-SEC-007, REQ-OBS-001: the traceback and `extra` fields go through the same filter."""
    try:
        raise ValueError("bad token bpc_AbCdEfGhIjKlMnOpQrSt")
    except ValueError:
        record = logging.LogRecord("t", logging.ERROR, "", 0, "failed", (), sys.exc_info())
    record.token = "plain-value"
    record.detail = {"url": "https://x/?api_key=K3Y"}
    line = json.loads(JsonFormatter().format(record))
    assert "AbCdEfGhIjKlMnOpQrSt" not in line["exception"]
    assert line["token"] == "[REDACTED]"
    assert "K3Y" not in line["detail"]["url"]
