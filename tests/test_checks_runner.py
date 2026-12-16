"""SCRUM-60: checks run in parallel, each source has 8 s including one retry (REQ-FUNC-039, REQ-REL-001,
REQ-REL-003, REQ-INT-013). No test calls a real source."""

import time
from unittest import mock

import pytest
import requests

from checks import runner
from checks.results import TRUE, Partner, utc_now
from checks.sources.base import SourceAdapter
from checks.sources.http import SourceUnavailable, post_within_budget
from checks.sources.vies import ViesAdapter

PARTNER = Partner(vat_number="ATU12345678", company_name="Muster Bau GmbH")
URL = "https://source.example/check"


class SleepingAdapter(SourceAdapter):
    """Answers TRUE after `seconds`."""

    def __init__(self, source, seconds):
        self.source = source
        self.checks = (f"{source.lower()}Check",)
        self.seconds = seconds

    def run(self, partner, deadline):
        time.sleep(self.seconds)
        return [self.result(self.checks[0], TRUE, utc_now())]


class FailingAdapter(SourceAdapter):
    source = "FAILING"
    checks = ("failingCheck",)

    def run(self, partner, deadline):
        raise ConnectionError("source is down")


def response(status):
    return mock.Mock(status_code=status)


# --- Parallel and independent (REQ-FUNC-039) ---


def test_req_func_039_sources_run_in_parallel():
    """Verifies REQ-FUNC-039."""
    adapters = [SleepingAdapter(name, 0.3) for name in ("A", "B", "C")]
    started = time.monotonic()
    results = runner.run_checks(PARTNER, adapters=adapters)
    # One after the other would take 0.9 s.
    assert time.monotonic() - started < 0.7
    assert [r.result for r in results] == [TRUE, TRUE, TRUE]


def test_req_func_039_slow_source_does_not_block_the_others(monkeypatch):
    """Verifies REQ-FUNC-039."""
    monkeypatch.setattr(runner, "SOURCE_TIME_BUDGET", 0.3)
    started = time.monotonic()
    results = runner.run_checks(PARTNER, adapters=[SleepingAdapter("SLOW", 5), SleepingAdapter("FAST", 0)])
    assert time.monotonic() - started < 1
    by_source = {r.source: r for r in results}
    assert (by_source["SLOW"].result, by_source["SLOW"].reason) == ("UNKNOWN", "SOURCE_UNAVAILABLE")
    assert by_source["FAST"].result == TRUE


def test_req_rel_001_failing_source_is_unknown_and_the_others_still_answer():
    """Verifies REQ-REL-001."""
    results = runner.run_checks(PARTNER, adapters=[FailingAdapter(), SleepingAdapter("OK", 0)])
    assert [(r.check, r.result, r.reason) for r in results] == [
        ("failingCheck", "UNKNOWN", "SOURCE_UNAVAILABLE"),
        ("okCheck", TRUE, None),
    ]


def test_req_int_013_default_budget_is_8_seconds():
    """Verifies REQ-INT-013."""
    assert runner.SOURCE_TIME_BUDGET == 8.0


# --- One retry within the budget (REQ-REL-003, REQ-INT-013) ---


@pytest.mark.parametrize("failure", [requests.Timeout(), requests.ConnectionError(), response(503)])
def test_req_rel_003_transient_error_is_retried_once(failure):
    """Verifies REQ-REL-003."""
    with mock.patch("checks.sources.http.requests.post", side_effect=[failure, response(200)]) as post:
        answer, queried_at = post_within_budget(URL, time.monotonic() + 8, json={})
    assert answer.status_code == 200
    assert post.call_count == 2
    assert queried_at <= utc_now()


def test_req_rel_003_second_failure_gives_up_with_the_last_error():
    """Verifies REQ-REL-003."""
    side_effect = [requests.Timeout(), response(502)]
    with mock.patch("checks.sources.http.requests.post", side_effect=side_effect) as post:
        with pytest.raises(SourceUnavailable) as error:
            post_within_budget(URL, time.monotonic() + 8)
    assert post.call_count == 2
    assert error.value.code == "HTTP_502"


def test_req_rel_003_client_error_is_not_retried():
    """Verifies REQ-REL-003."""
    with mock.patch("checks.sources.http.requests.post", return_value=response(400)) as post:
        answer, _ = post_within_budget(URL, time.monotonic() + 8)
    assert answer.status_code == 400
    assert post.call_count == 1


def test_req_int_013_first_attempt_gets_half_and_the_retry_the_rest():
    """Verifies REQ-INT-013, REQ-REL-003."""

    def slow_timeout(url, timeout, **kwargs):
        time.sleep(0.2)
        raise requests.Timeout()

    with mock.patch("checks.sources.http.requests.post", side_effect=slow_timeout) as post:
        with pytest.raises(SourceUnavailable):
            post_within_budget(URL, time.monotonic() + 8)
    first, second = (call.kwargs["timeout"] for call in post.call_args_list)
    assert first <= 4
    assert first < second <= 8 - 0.2


STALL = "stall"


def attempts(*steps):
    """A requests.post side effect: per attempt, STALL (wait the whole timeout, then time out) or an answer."""
    steps = list(steps)

    def post(url, timeout, **kwargs):
        step = steps.pop(0)
        if step == STALL:
            time.sleep(timeout)
            raise requests.Timeout()
        return step

    return post


def test_req_rel_003_stalled_first_attempt_leaves_time_for_the_retry():
    """Verifies REQ-REL-003, REQ-INT-013."""
    with mock.patch("checks.sources.http.requests.post", side_effect=attempts(STALL, response(200))) as post:
        answer, _ = post_within_budget(URL, time.monotonic() + 1)
    assert answer.status_code == 200
    assert post.call_count == 2


def test_req_rel_001_vies_stalls_then_answers_gives_the_normal_result(monkeypatch):
    """Verifies REQ-REL-001, REQ-REL-003."""
    monkeypatch.setattr(runner, "SOURCE_TIME_BUDGET", 1.0)
    answer = mock.Mock(status_code=200)
    answer.json.return_value = {"valid": True, "name": "MUSTER BAU GMBH", "address": "---"}
    with mock.patch("checks.sources.http.requests.post", side_effect=attempts(STALL, answer)):
        results = runner.run_checks(PARTNER, adapters=[ViesAdapter()])
    assert [(r.check, r.result) for r in results] == [("vatValid", TRUE), ("nameMatchesVat", TRUE)]


def test_req_rel_001_source_failing_both_attempts_still_reports_why(monkeypatch):
    """Verifies REQ-REL-001, REQ-INT-013."""
    monkeypatch.setattr(runner, "SOURCE_TIME_BUDGET", 2.0)
    with mock.patch("checks.sources.http.requests.post", side_effect=attempts(STALL, STALL)) as post:
        results = runner.run_checks(PARTNER, adapters=[ViesAdapter()])
    assert post.call_count == 2
    # The adapter answered in time with its own error code, not the runner's bare overrun result.
    expected = ("UNKNOWN", "SOURCE_UNAVAILABLE", {"error": "TIMEOUT"})
    assert [(r.result, r.reason, r.details) for r in results] == [expected, expected]


def test_req_int_013_no_attempt_after_the_deadline():
    """Verifies REQ-INT-013."""
    with mock.patch("checks.sources.http.requests.post") as post:
        with pytest.raises(SourceUnavailable) as error:
            post_within_budget(URL, time.monotonic() - 1)
    assert post.call_count == 0
    assert error.value.code == "TIMEOUT"


def test_req_int_013_no_retry_when_the_budget_ran_out_during_the_first_attempt():
    """Verifies REQ-INT-013."""

    def answer_late(url, timeout, **kwargs):
        time.sleep(0.15)
        raise requests.Timeout()

    with mock.patch("checks.sources.http.requests.post", side_effect=answer_late) as post:
        with pytest.raises(SourceUnavailable):
            post_within_budget(URL, time.monotonic() + 0.1)
    assert post.call_count == 1


# --- One source passes its result on to the next (SCRUM-96, REQ-FUNC-039) ---


class ChainAdapter(SourceAdapter):
    """Answers TRUE after `seconds`, records the partner it got, and passes `gives` on."""

    def __init__(self, source, depends_on=(), gives=None, seconds=0.0, fail=False):
        self.source = source
        self.checks = (f"{source.lower()}Check",)
        self.depends_on = depends_on
        self.gives = gives or {}
        self.seconds = seconds
        self.fail = fail
        self.got = None
        self.started = None

    def pass_on(self, results):
        return self.gives

    def run(self, partner, deadline):
        self.got, self.started = partner, time.monotonic()
        time.sleep(self.seconds)
        if self.fail:
            raise ConnectionError("source is down")
        return [self.result(self.checks[0], TRUE, utc_now())]


def chain(vies_fails=False, vies_seconds=0.0):
    vies = ChainAdapter(
        "VIES", gives={"vies_name": "STRABAG SE", "vies_address": "9500 Villach"}, seconds=vies_seconds, fail=vies_fails
    )
    firmenbuch = ChainAdapter("Firmenbuch", depends_on=("VIES",), gives={"firmenbuch_fn": "88983h"})
    bmf = ChainAdapter("BMF", depends_on=("VIES", "Firmenbuch"))
    gisa = ChainAdapter("GISA", depends_on=("VIES", "Firmenbuch"))
    return vies, firmenbuch, bmf, gisa


def test_req_func_039_vies_name_and_firmenbuch_fn_reach_the_later_checks():
    """REQ-FUNC-039: the VIES name reaches the Firmenbuch, BMF and GISA; the Firmenbuch FN reaches BMF and GISA."""
    vies, firmenbuch, bmf, gisa = chain()
    results = runner.run_checks(PARTNER, adapters=[vies, bmf, firmenbuch, gisa])
    assert [r.result for r in results] == [TRUE] * 4
    assert (firmenbuch.got.vies_name, firmenbuch.got.vies_address, firmenbuch.got.firmenbuch_fn) == (
        "STRABAG SE",
        "9500 Villach",
        "",
    )
    for later in (bmf, gisa):
        assert (later.got.vies_name, later.got.firmenbuch_fn) == ("STRABAG SE", "88983h")
        # The caller's input stays as it was.
        assert (later.got.vat_number, later.got.company_name) == (PARTNER.vat_number, PARTNER.company_name)
    assert vies.got == PARTNER


def test_req_func_039_vies_down_the_later_checks_run_with_the_input_only():
    """REQ-FUNC-039, REQ-REL-001: VIES fails → the Firmenbuch, BMF and GISA still run, with the given data only."""
    vies, firmenbuch, bmf, gisa = chain(vies_fails=True)
    results = runner.run_checks(PARTNER, adapters=[vies, firmenbuch, bmf, gisa])
    assert [(r.source, r.result) for r in results] == [
        ("VIES", "UNKNOWN"),
        ("Firmenbuch", TRUE),
        ("BMF", TRUE),
        ("GISA", TRUE),
    ]
    assert firmenbuch.got.vies_name == ""
    assert (gisa.got.vies_name, gisa.got.firmenbuch_fn) == ("", "88983h")


def test_req_int_013_a_source_that_overruns_does_not_hold_up_the_chain(monkeypatch):
    """REQ-INT-013: VIES overruns its budget → the Firmenbuch starts when that budget ends, with the input only."""
    monkeypatch.setattr(runner, "SOURCE_TIME_BUDGET", 0.3)
    vies, firmenbuch, bmf, gisa = chain(vies_seconds=3)
    started = time.monotonic()
    results = runner.run_checks(PARTNER, adapters=[vies, firmenbuch, bmf, gisa])
    assert time.monotonic() - started < 1.5
    assert [r.result for r in results] == ["UNKNOWN", TRUE, TRUE, TRUE]
    assert firmenbuch.got.vies_name == ""


def test_req_int_013_every_source_hanging_ends_after_three_budgets(monkeypatch):
    """REQ-INT-013: all sources never answer → the request ends after VIES, Firmenbuch and GISA budgets, one after
    the other (24 s with the real 8 s budget), and every check is UNKNOWN."""
    monkeypatch.setattr(runner, "SOURCE_TIME_BUDGET", 0.2)
    vies = ChainAdapter("VIES", seconds=3)
    firmenbuch = ChainAdapter("Firmenbuch", depends_on=("VIES",), seconds=3)
    bmf = ChainAdapter("BMF", depends_on=("VIES", "Firmenbuch"), seconds=3)
    gisa = ChainAdapter("GISA", depends_on=("VIES", "Firmenbuch"), seconds=3)
    hfu = ChainAdapter("HFU", seconds=3)
    started = time.monotonic()
    results = runner.run_checks(PARTNER, adapters=[vies, bmf, hfu, firmenbuch, gisa])
    elapsed = time.monotonic() - started
    assert 0.6 <= elapsed < 0.6 + 0.4
    assert [r.result for r in results] == ["UNKNOWN"] * 5


def test_req_func_039_sources_without_a_dependency_run_alongside_the_chain():
    """REQ-FUNC-039: HFU doesn't wait for VIES; each source in the chain has its own budget from its start."""
    vies = ChainAdapter("VIES", seconds=0.3)
    firmenbuch = ChainAdapter("Firmenbuch", depends_on=("VIES",), seconds=0.3)
    hfu = ChainAdapter("HFU", seconds=0.3)
    started = time.monotonic()
    runner.run_checks(PARTNER, adapters=[vies, hfu, firmenbuch])
    assert hfu.started - started < 0.15
    assert firmenbuch.started - started >= 0.3
    # Chain 0.6 s, HFU at the same time: not 0.9 s one after the other.
    assert time.monotonic() - started < 0.85


def test_req_func_039_a_source_cannot_change_the_callers_input():
    """REQ-FUNC-039: only the passed-on fields reach later sources; a fault in pass_on costs only that."""

    class Broken(ChainAdapter):
        def pass_on(self, results):
            raise ValueError("bad result")

    vies = ChainAdapter("VIES", gives={"vat_number": "DE999999999", "vies_name": "STRABAG SE", "vies_address": 7})
    broken = Broken("Firmenbuch", depends_on=("VIES",))
    gisa = ChainAdapter("GISA", depends_on=("VIES", "Firmenbuch"))
    results = runner.run_checks(PARTNER, adapters=[vies, broken, gisa])
    assert [r.result for r in results] == [TRUE] * 3
    assert (gisa.got.vat_number, gisa.got.vies_name, gisa.got.vies_address) == (PARTNER.vat_number, "STRABAG SE", "")


def test_req_func_039_a_dependency_that_does_not_apply_is_not_waited_for():
    """REQ-FUNC-038, REQ-FUNC-039: a source that doesn't apply to the partner holds up no one."""

    class NotApplicable(ChainAdapter):
        def applies_to(self, partner):
            return False

    vies = NotApplicable("VIES", gives={"vies_name": "never"})
    firmenbuch = ChainAdapter("Firmenbuch", depends_on=("VIES",))
    results = runner.run_checks(PARTNER, adapters=[vies, firmenbuch])
    assert [r.result for r in results] == ["NOT_APPLICABLE", TRUE]
    assert firmenbuch.got.vies_name == ""
