"""GET /api/v1/health: database and each source, with success and timeout counts of the last 24 h (REQ-OBS-002)."""

import time
from datetime import timedelta
from unittest import mock

import pytest
from django.db import OperationalError
from django.utils import timezone

from accounts.models import Organization, User
from checks import runner
from checks.models import CheckRequest, CheckRequestResult, SyncLog
from checks.results import Partner
from checks.sources.base import SourceAdapter

URL = "/api/v1/health"
OK = ("TRUE", "", {})
TIMEOUT = ("UNKNOWN", "SOURCE_UNAVAILABLE", {"error": "TIMEOUT"})
NETWORK_ERROR = ("UNKNOWN", "SOURCE_UNAVAILABLE", {"error": "NETWORK_ERROR"})
NOT_CONFIGURED = ("UNKNOWN", "SOURCE_UNAVAILABLE", {"error": "NOT_CONFIGURED"})


@pytest.fixture(autouse=True)
def no_cache(settings):
    settings.HEALTH_CACHE_SECONDS = 0


@pytest.fixture
def user(db):
    org = Organization.objects.create(
        name="Beispiel Bau GmbH", address="Hauptstraße 1", vat_number="ATU99999999", is_verified=True,
        terms_accepted_at=timezone.now(),
    )  # fmt: skip
    return User.objects.create_user(email="anna@beispielbau.at", password="x", organization=org, is_request_user=True)


def store(user, results, hours_ago=1):
    """A stored check request with the given (check, source, (result, reason, details)) results."""
    received = timezone.now() - timedelta(hours=hours_ago)
    request = CheckRequest.objects.create(
        organization=user.organization, requested_by=user, requested_by_name="Anna", channel="api",
        vat_number="ATU12345678", received_at=received, completed_at=received,
    )  # fmt: skip
    for position, (check, source, (result, reason, details)) in enumerate(results):
        CheckRequestResult.objects.create(
            request=request, position=position, check_name=check, result=result, reason=reason, source=source,
            data_timestamp=received, details=details,
        )  # fmt: skip
    return request


def vies(outcome):
    return [("vatValid", "VIES", outcome), ("nameMatchesVat", "VIES", outcome)]


def by_source(response):
    return {source["source"]: source for source in response.json()["sources"]}


def test_health_is_public_and_lists_the_database_and_every_registered_source(client, db):
    """REQ-OBS-002, REQ-INT-011: no token or login needed; one entry per source in registry order."""
    response = client.get(URL)
    assert response.status_code == 200
    body = response.json()
    assert body["database"]["status"] == "ok"
    assert isinstance(body["database"]["responseTimeMs"], int)
    assert [s["source"] for s in body["sources"]] == [a.source for a in runner.ADAPTERS]
    assert response["Cache-Control"] == "no-store"


def test_a_bad_token_does_not_lock_anybody_out_of_health(client, db):
    """REQ-INT-011: health is the one endpoint that needs no token, so a wrong one doesn't matter either."""
    response = client.get(URL, headers={"Authorization": "Bearer bpc_not-a-real-token"})
    assert response.status_code == 200


def test_counts_successes_timeouts_and_errors_of_the_last_24_hours(client, user):
    """REQ-OBS-002: one call per source and request (VIES has two checks), older calls are left out."""
    store(user, vies(OK))
    store(user, vies(TIMEOUT))
    store(user, vies(NETWORK_ERROR), hours_ago=0.5)
    store(user, vies(TIMEOUT), hours_ago=25)  # outside the window

    entry = by_source(client.get(URL))["VIES"]

    assert entry["last24h"] == {"calls": 3, "successes": 1, "timeouts": 1, "errors": 1, "notConfigured": 0}
    # The latest call failed.
    assert entry["status"] == "failing"
    assert entry["lastCallAt"].endswith("Z")


def test_a_source_that_answered_last_is_ok(client, user):
    """REQ-OBS-002: UNKNOWN for a reason other than SOURCE_UNAVAILABLE still means the source answered."""
    store(user, vies(TIMEOUT), hours_ago=2)
    store(user, vies(("UNKNOWN", "NO_DETAILS_FOUND", {})))

    entry = by_source(client.get(URL))["VIES"]

    assert entry["status"] == "ok"
    assert entry["last24h"]["successes"] == 1


def test_missing_api_key_and_unused_sources(client, user):
    """REQ-OBS-002: a source without its key is not_configured; a source nobody asked is no_data."""
    store(
        user, [("inBusinessLicenseRegister", "GISA", NOT_CONFIGURED), ("hasRequiredLicenses", "GISA", NOT_CONFIGURED)]
    )
    store(user, [("onHfuList", "OEGK", ("NOT_APPLICABLE", "", {}))])  # not asked: not a call

    sources = by_source(client.get(URL))

    assert sources["GISA"]["status"] == "not_configured"
    assert sources["GISA"]["last24h"] == {"calls": 1, "successes": 0, "timeouts": 0, "errors": 0, "notConfigured": 1}
    assert sources["OEGK"]["status"] == "no_data"
    assert sources["OEGK"]["last24h"]["calls"] == 0
    assert sources["OEGK"]["lastCallAt"] is None


def test_overall_status_is_degraded_when_a_source_fails(client, user):
    """REQ-OBS-002, REQ-REL-001: a failing source never makes the service down; the answer stays 200."""
    store(user, vies(TIMEOUT))
    response = client.get(URL)
    assert response.status_code == 200
    assert response.json()["status"] == "degraded"


def test_bmf_reports_its_sync_log(client, user):
    """REQ-OBS-002, REQ-FUNC-072, REQ-FUNC-073: last success, consecutive failures and the 48 h stale flag."""
    now = timezone.now()
    SyncLog.objects.create(
        source="BMF", start_time=now - timedelta(hours=3), end_time=now - timedelta(hours=3), outcome="success",
        number_of_entries=1712,
    )  # fmt: skip
    for hours in (2, 1):
        SyncLog.objects.create(
            source="BMF", start_time=now - timedelta(hours=hours), end_time=now - timedelta(hours=hours),
            outcome="failed", error_message="HTTP_503",
        )  # fmt: skip
    store(user, [("listedAsFakeCompany", "BMF", ("FALSE", "", {}))])

    entry = by_source(client.get(URL))["BMF"]

    assert entry["status"] == "ok"
    assert entry["sync"] | {"lastRunAt": None, "lastSuccessAt": None} == {
        "lastRunAt": None,
        "lastOutcome": "failed",
        "lastSuccessAt": None,
        "entries": 1712,
        "consecutiveFailures": 2,
        "stale": False,
    }


def test_bmf_without_a_good_sync_is_stale(client, db):
    """REQ-OBS-002, REQ-FUNC-073: never synced, or the last success is older than 48 h."""
    entry = by_source(client.get(URL))["BMF"]
    assert entry["status"] == "stale"
    assert entry["sync"]["stale"] is True
    assert client.get(URL).json()["status"] == "degraded"

    old = timezone.now() - timedelta(hours=49)
    SyncLog.objects.create(source="BMF", start_time=old, end_time=old, outcome="success", number_of_entries=1)
    assert by_source(client.get(URL))["BMF"]["sync"]["stale"] is True


def test_database_down_answers_503(client, db):
    """REQ-OBS-002: without the database the service is down; 503 lets the uptime monitor notice."""
    broken = mock.Mock()
    broken.cursor.side_effect = OperationalError("could not connect to postgres://app:s3cret@db/bpc")
    with mock.patch("monitoring.health.connection", broken):
        response = client.get(URL)
    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "down"
    assert body["database"] == {"status": "down", "error": "OperationalError"}
    assert "s3cret" not in response.content.decode()


def test_health_shows_nothing_of_any_organization(client, user):
    """REQ-OBS-002, REQ-FUNC-013: a public endpoint must not reveal tenants, partners or users."""
    store(user, vies(OK))
    text = client.get(URL).content.decode()
    for private in ("Beispiel", "ATU12345678", "anna@", "organization"):
        assert private not in text


# --- The runner records why a source gave no answer, so health can count timeouts ---


class SlowSource(SourceAdapter):
    source = "SLOW"
    checks = ("slowCheck",)

    def run(self, partner, deadline):
        time.sleep(2)
        return []


class BrokenSource(SourceAdapter):
    source = "BROKEN"
    checks = ("brokenCheck",)

    def run(self, partner, deadline):
        raise RuntimeError("bug")


def test_runner_marks_a_budget_overrun_as_timeout(monkeypatch):
    """REQ-OBS-002, REQ-INT-013: a source still running at the deadline counts as a timeout."""
    monkeypatch.setattr(runner, "SOURCE_TIME_BUDGET", 0.2)
    results = runner.run_checks(Partner("ATU12345678"), adapters=[SlowSource(), BrokenSource()])
    assert [(r.check, r.reason, r.details) for r in results] == [
        ("slowCheck", "SOURCE_UNAVAILABLE", {"error": "TIMEOUT"}),
        ("brokenCheck", "SOURCE_UNAVAILABLE", {"error": "ADAPTER_ERROR"}),
    ]


def test_health_calls_are_not_audited(client, db):
    """REQ-OBS-002, REQ-FUNC-061: the public health check writes no audit entry, so anyone calling it can't fill the
    audit log; other calls under /api/, also anonymous ones, still do."""
    from audit.models import AuditEntry

    assert client.get(URL).status_code == 200
    assert not AuditEntry.objects.exists()
    client.get("/api/v1/checks")
    assert AuditEntry.objects.filter(action=AuditEntry.Action.API_REQUEST).count() == 1
