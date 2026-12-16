"""SCRUM-83: GISA test double that reports SOURCE_UNAVAILABLE, and tests that a GISA failure only affects the
GISA checks (REQ-FUNC-039, REQ-REL-001, REQ-INT-013). GISA is never called for real.

`gisa_down` is the test double: it stands in for the GISA web service and fails in one chosen way. The real
GisaAdapter runs against it next to another source, through the runner, as in a real check request (SRS A1:
if access is withdrawn, the GISA checks are demonstrated against test doubles).
"""

import time
from contextlib import contextmanager
from unittest import mock

import pytest
import requests

from checks import runner
from checks.results import FALSE, SOURCE_UNAVAILABLE, TRUE, UNKNOWN, Partner, utc_now
from checks.sources.base import SourceAdapter
from checks.sources.gisa import GisaAdapter

PARTNER = Partner(vat_number="ATU12345678", company_register_number="123456a")
SOAP = "http://schemas.xmlsoap.org/soap/envelope/"
FAULT = (
    f'<s:Envelope xmlns:s="{SOAP}"><s:Body><s:Fault><faultcode>s:Server</faultcode>'
    "<faultstring>Fehler</faultstring></s:Fault></s:Body></s:Envelope>"
)


def reply(status, body=b""):
    return mock.Mock(status_code=status, content=body)


def gisa_error(code):
    """A SearchPersonJur answer with Returncode ERROR and one Meldung."""
    return reply(
        200,
        (
            f'<s:Envelope xmlns:s="{SOAP}"><s:Body>'
            '<SearchPersonJurResponse xmlns="http://gisa.wien.gv.at/public_svc/V2"><SearchPersonJurResult xmlns="">'
            f"<Returncode>ERROR</Returncode><MeldungListe><Meldung><Code>{code}</Code></Meldung></MeldungListe>"
            "</SearchPersonJurResult></SearchPersonJurResponse></s:Body></s:Envelope>"
        ).encode(),
    )


# Each way GISA can fail, with the error code the check reports (docs/sources/gisa.md, "Error cases").
FAILURES = {
    "timeout": ([requests.Timeout(), requests.Timeout()], "TIMEOUT"),
    "network error": ([requests.ConnectionError(), requests.ConnectionError()], "NETWORK_ERROR"),
    "server error twice": ([reply(503), reply(503)], "HTTP_503"),
    "SOAP fault": ([reply(500, FAULT.encode())], "SOAP_FAULT"),
    "key rejected": ([gisa_error(300)], "INVALID_API_KEY"),
    "other GISA error": ([gisa_error(1050)], "GISA_ERROR"),
    "not XML": ([reply(200, b"<html>Wartungsarbeiten</html")], "INVALID_RESPONSE"),
    "client error": ([reply(403)], "HTTP_403"),
}


@contextmanager
def gisa_down(answers):
    """Test double for the GISA web service: every call gets the next of `answers` (an exception or a reply)."""
    with mock.patch("checks.sources.http.requests.post", side_effect=list(answers)) as post:
        yield post


@pytest.fixture(autouse=True)
def api_key(monkeypatch):
    monkeypatch.setenv("GISA_API_KEY", "test-gisa-key")


class OtherSource(SourceAdapter):
    """Stands for the other sources (VIES, BMF, …): answers TRUE without any HTTP call."""

    source = "OTHER"
    checks = ("otherCheck",)

    def run(self, partner, deadline):
        return [self.result("otherCheck", TRUE, utc_now())]


def by_check(results):
    return {r.check: r for r in results}


def assert_gisa_unavailable(results, error=None):
    """Every GISA check is UNKNOWN / SOURCE_UNAVAILABLE (with `error` if given); the other source still answers."""
    results = by_check(results)
    assert results["otherCheck"].result == TRUE
    for name in GisaAdapter.checks:
        assert (results[name].result, results[name].reason) == (UNKNOWN, SOURCE_UNAVAILABLE), name
        assert results[name].source == "GISA"
        if error:
            assert results[name].details == {"error": error}, name


@pytest.mark.parametrize("failure", FAILURES.values(), ids=FAILURES.keys())
def test_req_rel_001_each_gisa_failure_only_affects_the_gisa_checks(failure):
    """REQ-REL-001, REQ-FUNC-039: any GISA failure → only its checks UNKNOWN / SOURCE_UNAVAILABLE."""
    answers, error = failure
    with gisa_down(answers):
        results = runner.run_checks(PARTNER, adapters=[OtherSource(), GisaAdapter()])
    assert_gisa_unavailable(results, error)


def test_req_func_039_gisa_stubbed_to_fail_leaves_the_other_checks_true():
    """REQ-FUNC-039: the SRS acceptance test, "GISA stubbed to fail → all other checks still TRUE/FALSE"."""
    with gisa_down(FAILURES["timeout"][0]):
        results = runner.run_checks(PARTNER, adapters=[OtherSource(), GisaAdapter()])
    assert [r.check for r in results] == ["otherCheck", *GisaAdapter.checks]
    assert_gisa_unavailable(results)


def test_req_rel_001_unexpected_exception_in_the_gisa_adapter_is_contained():
    """REQ-REL-001: a bug that raises inside the GISA adapter only makes the GISA checks unavailable."""
    with mock.patch("checks.sources.gisa.parse_search", side_effect=RuntimeError("bug")), gisa_down([reply(200)]):
        results = runner.run_checks(PARTNER, adapters=[OtherSource(), GisaAdapter()])
    assert_gisa_unavailable(results)


def test_req_int_013_gisa_slower_than_the_budget_is_cut_off(monkeypatch):
    """REQ-INT-013: GISA still busy when the budget ends → UNKNOWN / SOURCE_UNAVAILABLE, the answer isn't delayed."""
    monkeypatch.setattr(runner, "SOURCE_TIME_BUDGET", 0.3)

    def slow(*args, **kwargs):
        time.sleep(1)
        raise requests.Timeout()

    started = time.monotonic()
    with mock.patch("checks.sources.http.requests.post", side_effect=slow):
        results = runner.run_checks(PARTNER, adapters=[OtherSource(), GisaAdapter()])
    assert time.monotonic() - started < 0.9
    assert_gisa_unavailable(results)


def test_req_int_013_gisa_without_api_key_is_unavailable_without_a_call(monkeypatch):
    """REQ-INT-013: no GISA_API_KEY (e.g. access withdrawn, SRS A1) → NOT_CONFIGURED, GISA is never called."""
    monkeypatch.delenv("GISA_API_KEY")
    with gisa_down([]) as post:
        results = runner.run_checks(PARTNER, adapters=[OtherSource(), GisaAdapter()])
    assert post.call_count == 0
    assert_gisa_unavailable(results, "NOT_CONFIGURED")


NO_HITS = (
    f'<s:Envelope xmlns:s="{SOAP}"><s:Body><SearchPersonJurResponse xmlns="http://gisa.wien.gv.at/public_svc/V2">'
    '<SearchPersonJurResult><GewerbeListe xmlns=""/></SearchPersonJurResult></SearchPersonJurResponse>'
    "</s:Body></s:Envelope>"
)


def slow_answer(*args, **kwargs):
    time.sleep(0.6)
    return reply(200, NO_HITS.encode())


def test_req_int_013_web_form_checks_have_no_gisa_budget(monkeypatch):
    """REQ-INT-013: with GISA in `without_budget` (web form) a GISA slower than the budget still answers, while
    the other sources keep their budget (SCRUM-100)."""
    monkeypatch.setattr(runner, "SOURCE_TIME_BUDGET", 0.3)
    with mock.patch("checks.sources.http.requests.post", side_effect=slow_answer):
        results = runner.run_checks(PARTNER, adapters=[OtherSource(), GisaAdapter()], without_budget=("GISA",))
    results = by_check(results)
    assert results["inBusinessLicenseRegister"].result == FALSE
    assert results["otherCheck"].result == TRUE


def test_req_int_013_source_without_budget_is_still_stopped_by_the_guard(monkeypatch):
    """REQ-INT-013: a source without a budget that hangs is still cut off after UNBUDGETED_LIMIT."""
    monkeypatch.setattr(runner, "UNBUDGETED_LIMIT", 0.3)
    with mock.patch("checks.sources.http.requests.post", side_effect=slow_answer):
        started = time.monotonic()
        results = runner.run_checks(PARTNER, adapters=[OtherSource(), GisaAdapter()], without_budget=("GISA",))
    assert time.monotonic() - started < 0.55
    assert_gisa_unavailable(results)
