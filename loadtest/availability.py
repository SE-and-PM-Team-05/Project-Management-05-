"""Requests every half second during a deploy or rollback: none may fail (REQ-AVAIL-002, docs/operations.md).

    python -m loadtest.availability --url https://<your-service>.onrender.com --duration 600

Asks GET /healthz 120 times a minute, which costs nothing and doesn't touch the database. Start it, trigger the deploy
or the rollback on Render, and let it run until the new version is live. Passes (exit code 0) if every answer was 200;
any other status or a request without an answer (30 s) means the switch was not free of downtime. Prints the longest
answer time, which shows the moment Render switched instances.
"""

import argparse
import sys
import time

import requests

from .run import CLIENT_TIMEOUT, run_schedule, summarize


def probe(session, url, timeout=CLIENT_TIMEOUT):
    started = time.monotonic()
    try:
        response = session.get(url.rstrip("/") + "/healthz", timeout=timeout)
    except requests.RequestException as error:
        return None, time.monotonic() - started, type(error).__name__, None, []
    return response.status_code, time.monotonic() - started, None, response.headers.get("X-Request-Id"), []


def evaluate_availability(samples):
    """REQ-AVAIL-002: passed, summary and the reasons it failed."""
    summary = summarize(samples)
    failed = [s for s in samples if s.status != 200]
    reasons = [f"{len(failed)} of {len(samples)} requests did not answer 200 (see statuses)"] if failed else []
    if not samples:
        reasons.append("no requests were sent")
    return not reasons, summary, reasons


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--url", required=True)
    parser.add_argument("--duration", type=float, default=600, help="seconds (default 600)")
    parser.add_argument("--rate", type=float, default=120, help="requests per minute (default 120)")
    args = parser.parse_args(argv)
    count = int(args.rate * args.duration / 60)
    print(f"availability: {count} requests to {args.url}/healthz at {args.rate:g} per minute; deploy now")

    def send(index, local):
        if not hasattr(local, "session"):
            local.session = requests.Session()
        return probe(local.session, args.url)

    def progress(sample):
        if sample.status != 200:
            print(
                f"  #{sample.index + 1}: {sample.status or sample.error} after {sample.seconds:.2f} s", file=sys.stderr
            )

    passed, summary, reasons = evaluate_availability(run_schedule(count, args.rate, send, progress=progress))
    print(summary)
    print("PASSED" if passed else "FAILED: " + "; ".join(reasons))
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
