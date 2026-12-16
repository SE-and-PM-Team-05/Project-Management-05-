"""The load-test tool judges REQ-PERF-001 and REQ-PERF-004 correctly, and gunicorn is sized for them.

The load tests themselves run against a deployed service (docs/load-test.md); these tests check the tool's verdicts
and schedule without any network.
"""

import runpy
import time
from pathlib import Path

import pytest

from loadtest.run import Sample, evaluate_latency, evaluate_throughput, percentile, run_schedule
from monitoring.logs import JsonFormatter

ROOT = Path(__file__).resolve().parent.parent


def samples(statuses_and_seconds, late_by=0.0):
    return [
        Sample(index=i, scheduled_at=i * 0.3, started_at=i * 0.3 + late_by, seconds=seconds, status=status)
        for i, (status, seconds) in enumerate(statuses_and_seconds)
    ]


def test_p95_of_100_values_is_the_95th_smallest():
    """REQ-PERF-001: nearest-rank percentile, so the 5 slowest of 100 checks may exceed the limit."""
    values = list(range(1, 101))
    assert percentile(values, 95) == 95
    assert percentile(values, 50) == 50
    assert percentile([7.0], 95) == 7.0
    assert percentile([], 95) is None


def test_latency_passes_when_p95_is_at_most_10_seconds():
    """REQ-PERF-001: 95 checks at 2 s and 5 slow ones at 30 s still pass."""
    passed, summary, reasons = evaluate_latency(samples([(200, 2.0)] * 95 + [(200, 30.0)] * 5))
    assert passed, reasons
    assert summary["p95Seconds"] == 2.0


def test_latency_fails_when_p95_is_over_10_seconds():
    """REQ-PERF-001: with 6 of 100 slow checks the 95th percentile is slow."""
    passed, summary, reasons = evaluate_latency(samples([(200, 2.0)] * 94 + [(200, 10.5)] * 6))
    assert not passed
    assert summary["p95Seconds"] == 10.5
    assert reasons == ["p95 is 10.5 s, more than 10.0 s"]


def test_latency_needs_every_check_to_succeed():
    """REQ-PERF-001: a 429 or 500 means the run did not measure 100 checks."""
    passed, _, reasons = evaluate_latency(samples([(200, 1.0)] * 99 + [(429, 0.1)]))
    assert not passed
    assert "1 of 100 checks did not answer 200" in reasons[0]


def test_throughput_accepts_429_but_nothing_else():
    """REQ-PERF-004: no errors other than 429."""
    ok, summary, _ = evaluate_throughput(samples([(200, 1.0)] * 900 + [(429, 0.1)] * 100), planned=1000)
    assert ok
    assert summary["statuses"] == {"200": 900, "429": 100}

    failed, _, reasons = evaluate_throughput(samples([(200, 1.0)] * 998 + [(502, 30.0), (None, 30.0)]), planned=1000)
    assert not failed
    assert reasons == ["2 answers were neither 200 nor 429 (see statuses)"]


def test_throughput_fails_if_the_client_could_not_keep_the_schedule():
    """REQ-PERF-004: a client that sends late would test a lower rate than 200 per minute."""
    passed, _, reasons = evaluate_throughput(samples([(200, 1.0)] * 1000, late_by=2.0), planned=1000)
    assert not passed
    assert "within 1 s of their planned time" in reasons[0]


def test_requests_are_sent_on_a_fixed_schedule_without_waiting_for_answers():
    """REQ-PERF-004: open loop: 10 requests at 600 per minute start 0.1 s apart even if each takes 0.5 s."""

    def slow_send(index, local):
        time.sleep(0.5)
        return 200, 0.5, None, f"r{index}", []

    started = time.monotonic()
    result = run_schedule(10, 600, slow_send)
    elapsed = time.monotonic() - started

    assert [s.index for s in result] == list(range(10))
    assert all(abs(s.started_at - s.scheduled_at) < 0.05 for s in result)
    # One after the other would take 5 s.
    assert elapsed < 2


@pytest.fixture
def gunicorn_settings(monkeypatch):
    monkeypatch.delenv("WEB_CONCURRENCY", raising=False)
    monkeypatch.delenv("GUNICORN_THREADS", raising=False)
    return runpy.run_path(str(ROOT / "gunicorn.conf.py"))


def test_gunicorn_serves_16_checks_at_a_time(gunicorn_settings):
    """REQ-PERF-004, REQ-PERF-001: 200 checks per minute at 2-3 s each need about 10 in parallel (docs/capacity.md)."""
    assert gunicorn_settings["workers"] * gunicorn_settings["threads"] >= 16
    # Longer than a synchronous API check can take: VIES, Firmenbuch and GISA 8 s each, one after the other (SRS
    # REQ-INT-013 since 2.17). Web form checks have no GISA budget (SRS 2.16); SCRUM-100 sets their timeout.
    assert gunicorn_settings["timeout"] > 24


def test_gunicorn_logs_json_too(gunicorn_settings):
    """REQ-OBS-001: gunicorn's own lines use the app's formatter."""
    assert gunicorn_settings["logconfig_dict"]["formatters"]["json"]["()"] is JsonFormatter


def test_stub_sources_keep_the_order_of_the_real_ones(monkeypatch):
    """REQ-PERF-004: the stubs wait in the same order as the real sources (VIES, then the Firmenbuch, then BMF and
    GISA; REQ-FUNC-039), so the throughput test measures the time a check really takes."""
    from checks import runner

    real = list(runner.ADAPTERS)
    monkeypatch.setattr(runner, "ADAPTERS", list(real))  # stub_wsgi replaces it; undone after the test
    from loadtest import stub_wsgi

    stub_wsgi.stub_sources()
    stubbed = {adapter.source: adapter for adapter in runner.ADAPTERS}
    for adapter in real:
        assert tuple(stubbed[adapter.source].depends_on) == tuple(adapter.depends_on)
    assert any(adapter.depends_on for adapter in real)  # the chain exists, so the check above means something
