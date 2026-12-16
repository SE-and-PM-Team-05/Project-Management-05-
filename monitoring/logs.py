"""Structured JSON log lines with request ID and organization ID, and without secrets (REQ-OBS-001, REQ-SEC-007).

Every log line is one JSON object on stdout: timestamp (UTC), level, logger, message, requestId, organizationId,
the exception if there is one, and any `extra={...}` fields of the call. The hosting provider keeps stdout as the log;
see docs/observability.md for the retention settings.

Plain Python without Django, so gunicorn can use the same formatter for its own lines (gunicorn.conf.py).
"""

import contextlib
import contextvars
import json
import logging
import os
import re
import uuid
from datetime import UTC, datetime

# Set per request by monitoring.middleware and per run by the sync command. Context variables follow the code into
# the source threads of checks.runner, which copies the context for each thread.
request_id_var = contextvars.ContextVar("request_id", default=None)
organization_id_var = contextvars.ContextVar("organization_id", default=None)

# An X-Request-Id sent by the caller is reused if it looks like an ID, so a customer can match our log to theirs;
# anything else is replaced, so a caller can't write arbitrary text into our log.
INCOMING_REQUEST_ID = re.compile(r"^[A-Za-z0-9._-]{8,64}$")


def new_request_id():
    return uuid.uuid4().hex


def valid_request_id(value):
    return bool(value) and bool(INCOMING_REQUEST_ID.fullmatch(value))


@contextlib.contextmanager
def log_context(request_id=None, organization_id=None):
    """Tag every log line written inside the block, e.g. one sync run, with a request ID and organization ID."""
    request_token = request_id_var.set(request_id)
    organization_token = organization_id_var.set(organization_id)
    try:
        yield
    finally:
        organization_id_var.reset(organization_token)
        request_id_var.reset(request_token)


# --- Redaction (REQ-SEC-007) ---

REDACTED = "[REDACTED]"
# Applied to every string of a log line: the message, the exception text and extra fields.
PATTERNS = [
    # API tokens (accounts.models.ApiToken): "bpc_" and 320 random bits.
    (re.compile(r"bpc_[A-Za-z0-9_-]{8,}"), "bpc_" + REDACTED),
    (re.compile(r"(?i)\b(bearer\s+)[A-Za-z0-9._~+/=-]+"), r"\1" + REDACTED),
    # key=value or "key": "value" pairs with a secret-sounding name, e.g. in a URL or a dict.
    (
        re.compile(
            r"(?i)\b(password|passwd|secret|client_secret|api[_-]?key|apikey|token|authorization|sessionid|csrftoken)"
            r"(['\"]?\s*[:=]\s*['\"]?)([^\s'\"&,;}<]+)"
        ),
        r"\1\2" + REDACTED,
    ),
    # SOAP bodies carry the GISA key as <Apikey>…</Apikey> (checks/sources/gisa.py).
    (re.compile(r"(?i)(<(?:\w+:)?api-?key>)[^<]*"), r"\1" + REDACTED),
    # Credentials in a URL, e.g. a DATABASE_URL in an error message.
    (re.compile(r"(://[^/\s:@]+:)[^@\s/]+@"), r"\1" + REDACTED + "@"),
    # Invitation links carry their token in the path (accounts/urls.py); Django logs the path of a 404.
    (re.compile(r"(/team/accept/)[^/\s?#'\"]+"), r"\1" + REDACTED),
]
# Values of these variables are removed wherever they appear, whatever the text around them.
SECRET_VARIABLES = (
    "DJANGO_SECRET_KEY",
    "KEYCLOAK_CLIENT_SECRET",
    "EMAIL_HOST_PASSWORD",
    "FIRMENBUCH_API_KEY",
    "GISA_API_KEY",
)


def known_secrets():
    """The configured secret values; short values are skipped, they would match ordinary words."""
    values = (os.environ.get(name, "").strip() for name in SECRET_VARIABLES)
    return sorted((v for v in values if len(v) >= 8), key=len, reverse=True)


def redact(text, secrets=()):
    for secret in secrets:
        text = text.replace(secret, REDACTED)
    for pattern, replacement in PATTERNS:
        text = pattern.sub(replacement, text)
    return text


SECRET_KEY_NAME = re.compile(r"(?i)password|secret|api[_-]?key|token|authorization|cookie")


def redact_value(value, secrets=()):
    """Redact every string inside a JSON-like value; anything else becomes its str() first.

    The value of a dict key with a secret-sounding name, e.g. {"token": …}, is removed whatever it is.
    """
    if isinstance(value, str):
        return redact(value, secrets)
    if isinstance(value, bool | int | float) or value is None:
        return value
    if isinstance(value, dict):
        return {
            str(k): REDACTED if SECRET_KEY_NAME.search(str(k)) else redact_value(v, secrets) for k, v in value.items()
        }
    if isinstance(value, list | tuple):
        return [redact_value(v, secrets) for v in value]
    return redact(str(value), secrets)


# --- Formatter ---

# Attributes every LogRecord has; anything else came from `extra={...}` and is written as a field.
STANDARD_ATTRIBUTES = set(vars(logging.LogRecord("", 0, "", 0, "", (), None))) | {"message", "asctime"}
# Extra attributes that are never written: Django's request object would show the full path and headers.
SKIPPED_EXTRAS = {"request", "server_time", "taskName"}


def utc_timestamp(seconds):
    """ISO 8601 in UTC with milliseconds and a trailing Z, e.g. 2026-12-04T22:31:05.123Z."""
    return datetime.fromtimestamp(seconds, UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class JsonFormatter(logging.Formatter):
    """One JSON object per line (REQ-OBS-001), with secrets removed (REQ-SEC-007)."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.secrets = known_secrets()

    def format(self, record):
        entry = {
            "timestamp": utc_timestamp(record.created),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "requestId": request_id_var.get(),
            "organizationId": organization_id_var.get(),
        }
        for key, value in vars(record).items():
            if key not in STANDARD_ATTRIBUTES and key not in SKIPPED_EXTRAS and key not in entry:
                entry[key] = value
        if record.exc_info:
            entry["exception"] = self.formatException(record.exc_info)
        elif record.exc_text:
            entry["exception"] = record.exc_text
        if record.stack_info:
            entry["stack"] = self.formatStack(record.stack_info)
        return json.dumps(redact_value(entry, self.secrets), ensure_ascii=False)
