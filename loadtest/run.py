"""Load tests for POST /api/v1/checks (REQ-PERF-001, REQ-PERF-004). How to run them: docs/load-test.md.

    python -m loadtest.run latency --url https://<service> --tokens tokens.txt --vat-file vats.txt
    python -m loadtest.run throughput --url https://<staging> --tokens tokens.txt

latency     100 checks against the real sources, paced below the rate limit; passes if every check answers 200
            and the 95th percentile of the response times is at most 10 s (REQ-PERF-001).
throughput  200 checks per minute for 5 minutes, spread over the tokens of several users; passes if every answer is
            200 or 429, none fails or times out, and at least 95 % of the planned checks were sent on time
            (REQ-PERF-004).

Requests are sent on a fixed schedule ("open loop"): a slow answer doesn't delay the next request, as with real
clients. Exit code 0 means passed, 1 failed, 2 wrong usage. Needs only `requests`, which the app already uses.
Tokens are read from a file or the BPC_TOKENS variable, never from the command line, which other users of the
machine and the shell history can see.
"""

import argparse
import json
import math
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import requests

CHECKS_PATH = "/api/v1/checks"
# Seconds; the same as gunicorn's provisional timeout (docs/capacity.md). A synchronous API check answers within 24 s
# (VIES, Firmenbuch and GISA 8 s each, SRS REQ-INT-013), so a longer wait counts as a failure.
CLIENT_TIMEOUT = 30
P95_LIMIT = 10.0  # REQ-PERF-001
ALLOWED_THROUGHPUT_STATUSES = {200, 429}  # REQ-PERF-004: no errors other than 429
MIN_SHARE_SENT_ON_TIME = 0.95
RATE_LIMIT_PER_USER = 30  # checks per minute and user (REQ-SEC-003)


@dataclass
class Sample:
    """One check request as the client saw it."""

    index: int
    scheduled_at: float  # seconds after the test started
    started_at: float
    seconds: float | None = None
    status: int | None = None
    error: str | None = None  # e.g. "Timeout" when no answer came
    request_id: str | None = None  # X-Request-Id, to find the request in the app log
    unavailable_sources: list[str] = field(default_factory=list)  # sources that answered UNKNOWN / SOURCE_UNAVAILABLE


# --- Evaluation (pure functions, tested in tests/test_load_test_tool.py) ---


def percentile(values, p):
    """The p-th percentile by the nearest-rank method: the smallest value with at least p % of the values at or
    below it. With 100 values the 95th percentile is the 95th smallest."""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(0, math.ceil(p / 100 * len(ordered)) - 1)]


def summarize(samples):
    times = [s.seconds for s in samples if s.status == 200 and s.seconds is not None]
    statuses = {}
    for s in samples:
        key = str(s.status) if s.status is not None else (s.error or "no answer")
        statuses[key] = statuses.get(key, 0) + 1
    started = [s.started_at for s in samples]
    span = max(started) - min(started) if len(started) > 1 else 0
    return {
        "requests": len(samples),
        "statuses": dict(sorted(statuses.items())),
        "p50Seconds": _round(percentile(times, 50)),
        "p95Seconds": _round(percentile(times, 95)),
        "maxSeconds": _round(max(times) if times else None),
        # Over the time the requests were started in: (n - 1) intervals.
        "achievedPerMinute": round((len(samples) - 1) / span * 60, 1) if span else None,
        "maxStartDelaySeconds": _round(max((s.started_at - s.scheduled_at for s in samples), default=0)),
        "checksWithUnavailableSources": sum(1 for s in samples if s.unavailable_sources),
    }


def evaluate_latency(samples, limit=P95_LIMIT):
    """REQ-PERF-001: passed, summary and the reasons it failed."""
    summary = summarize(samples)
    reasons = []
    not_ok = [s for s in samples if s.status != 200]
    if not samples:
        reasons.append("no requests were sent")
    if not_ok:
        reasons.append(f"{len(not_ok)} of {len(samples)} checks did not answer 200 (see statuses)")
    if summary["p95Seconds"] is not None and summary["p95Seconds"] > limit:
        reasons.append(f"p95 is {summary['p95Seconds']} s, more than {limit} s")
    return not reasons, summary, reasons


def evaluate_throughput(samples, planned):
    """REQ-PERF-004: passed, summary and the reasons it failed. `planned` is the number of checks of the schedule."""
    summary = summarize(samples)
    reasons = []
    unexpected = [s for s in samples if s.status not in ALLOWED_THROUGHPUT_STATUSES]
    if unexpected:
        reasons.append(f"{len(unexpected)} answers were neither 200 nor 429 (see statuses)")
    # A client that can't keep up would send fewer requests and make the server look better than it is.
    on_time = sum(1 for s in samples if s.started_at - s.scheduled_at <= 1.0)
    if on_time < planned * MIN_SHARE_SENT_ON_TIME:
        reasons.append(f"only {on_time} of {planned} checks were sent within 1 s of their planned time")
    return not reasons, summary, reasons


def _round(value):
    return round(value, 3) if value is not None else None


# --- Sending ---


def send_check(session, url, token, vat_number, timeout=CLIENT_TIMEOUT):
    """POST one check; returns (status, seconds, error, request ID, sources that were unavailable)."""
    started = time.monotonic()
    try:
        response = session.post(
            url.rstrip("/") + CHECKS_PATH,
            json={"vatNumber": vat_number},
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
            timeout=timeout,
        )
    except requests.RequestException as error:
        return None, time.monotonic() - started, type(error).__name__, None, []
    seconds = time.monotonic() - started
    unavailable = []
    if response.status_code == 200:
        try:
            checks = response.json().get("checks", [])
            unavailable = sorted({c["source"] for c in checks if c.get("reason") == "SOURCE_UNAVAILABLE"})
        except Exception:  # an unexpected body only means the sources can't be listed
            pass
    return response.status_code, seconds, None, response.headers.get("X-Request-Id"), unavailable


def run_schedule(count, per_minute, send, max_in_flight=128, progress=None):
    """Start `send(index)` `count` times, one every 60 / per_minute seconds, without waiting for answers.

    `send` returns (status, seconds, error, request ID, unavailable sources). Returns the Samples in index order.
    """
    interval = 60.0 / per_minute
    samples = [None] * count
    local = threading.local()
    start = time.monotonic()

    def task(index, scheduled_at):
        started_at = time.monotonic() - start
        status, seconds, error, request_id, unavailable = send(index, local)
        samples[index] = Sample(index, scheduled_at, started_at, seconds, status, error, request_id, unavailable)
        if progress:
            progress(samples[index])

    with ThreadPoolExecutor(max_workers=max_in_flight, thread_name_prefix="load") as pool:
        for index in range(count):
            scheduled_at = index * interval
            delay = start + scheduled_at - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            pool.submit(task, index, scheduled_at)
    return samples


def read_lines(path):
    return [line.strip() for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip()]


def load_tokens(path):
    tokens = read_lines(path) if path else [t.strip() for t in os.environ.get("BPC_TOKENS", "").split(",")]
    return [t for t in tokens if t and not t.startswith("#")]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("mode", choices=["latency", "throughput"])
    parser.add_argument("--url", required=True, help="base address of the service, e.g. https://example.onrender.com")
    parser.add_argument("--tokens", help="file with one API token per line (default: BPC_TOKENS, comma-separated)")
    parser.add_argument("--count", type=int, help="checks to send (latency: 100; throughput: rate x duration)")
    parser.add_argument("--rate", type=float, help="checks per minute (latency: 25; throughput: 200)")
    parser.add_argument("--duration", type=float, default=300, help="throughput: seconds (default 300)")
    parser.add_argument("--vat", action="append", default=[], help="VAT number to check; repeat for several")
    parser.add_argument("--vat-file", help="file with one VAT number per line, used in turn")
    parser.add_argument("--report", help="write the samples and the result as JSON to this file")
    args = parser.parse_args(argv)

    tokens = load_tokens(args.tokens)
    vats = args.vat + (read_lines(args.vat_file) if args.vat_file else [])
    if not tokens:
        parser.error("no API tokens: give --tokens FILE or set BPC_TOKENS")
    if args.mode == "latency":
        rate = args.rate or 25
        count = args.count or 100
        if not vats:
            parser.error("latency runs against the real sources: give real partners with --vat or --vat-file")
    else:
        rate = args.rate or 200
        count = args.count or int(rate * args.duration / 60)
        vats = vats or ["ATU12345678"]
    per_user = rate / len(tokens)
    if per_user > RATE_LIMIT_PER_USER:
        users_needed = math.ceil(rate / RATE_LIMIT_PER_USER)
        print(
            f"Note: {per_user:.0f} checks per minute per token is above the limit of {RATE_LIMIT_PER_USER} per user; "
            f"expect 429s unless the tokens belong to at least {users_needed} different users.",
            file=sys.stderr,
        )

    print(f"{args.mode}: {count} checks at {rate:g} per minute against {args.url} with {len(tokens)} token(s)")

    def send(index, local):
        if not hasattr(local, "session"):
            local.session = requests.Session()
        return send_check(local.session, args.url, tokens[index % len(tokens)], vats[index % len(vats)])

    def progress(sample):
        if sample.index % 25 == 24 or sample.status not in (200, 429):
            shown = sample.status or sample.error
            print(f"  #{sample.index + 1}: {shown} after {sample.seconds:.2f} s", file=sys.stderr)

    started = datetime.now(UTC)
    samples = run_schedule(count, rate, send, progress=progress)
    if args.mode == "latency":
        passed, summary, reasons = evaluate_latency(samples)
    else:
        passed, summary, reasons = evaluate_throughput(samples, count)

    print(json.dumps(summary, indent=2))
    print("PASSED" if passed else "FAILED: " + "; ".join(reasons))
    if args.report:
        report = {
            "mode": args.mode,
            "url": args.url,
            "startedAt": started.isoformat(timespec="seconds"),
            "plannedPerMinute": rate,
            "planned": count,
            "tokens": len(tokens),
            "passed": passed,
            "reasons": reasons,
            "summary": summary,
            "samples": [asdict(s) for s in samples],
        }
        Path(args.report).write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(f"Report: {args.report}")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
