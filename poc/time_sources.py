#!/usr/bin/env python3
"""How fast do the live sources answer? (SCRUM-105)

Since SCRUM-105 the first attempt of a source call may wait only about half of the 8 s budget (about 3.9 s),
so a retry still fits. This script calls VIES, HFU, the Firmenbuch and GISA a few times through the real
adapters and prints how long each HTTP call took, to check that every source normally answers well within that.

Each call gets a generous 30 s budget here, so a slow answer is measured instead of cut off. Keys are read from
FIRMENBUCH_API_KEY and GISA_API_KEY in the environment or the .env file and are never printed; a source without
its key, and HFU without --org, is skipped.

Run from the repository root with the project's virtual environment active:

    python poc/time_sources.py [--runs 10] [--vat ATU37301503] [--fn 88983h] [--org <your organization's VAT>]

The defaults are STRABAG SE. HFU logs every query under the --org VAT number, so pass only your own
organization's number.
"""

import argparse
import os
import statistics
import sys
import time
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import requests  # noqa: E402

from checks.results import Partner  # noqa: E402
from checks.sources.firmenbuch import FirmenbuchAdapter  # noqa: E402
from checks.sources.gisa import GisaAdapter  # noqa: E402
from checks.sources.hfu import HfuAdapter  # noqa: E402
from checks.sources.http import attempt_timeout  # noqa: E402
from checks.sources.vies import ViesAdapter  # noqa: E402

BUDGET = 30  # seconds per adapter run, far above the real 8 s
PAUSE = 1  # seconds between runs, to stay well inside every source's quota


def load_env_file(path):
    """KEY=value lines from .env, as config/settings.py reads them; real environment variables win."""
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                key, value = line.split("=", 1)
                os.environ.setdefault(key.strip(), value.strip())


def timed_run(adapter, partner):
    """Run the adapter once; return (seconds of each HTTP call with its outcome, the adapter's results)."""
    real_post = requests.post
    calls = []

    def recording_post(url, **kwargs):
        started = time.monotonic()
        try:
            response = real_post(url, **kwargs)
        except requests.RequestException as error:
            calls.append((time.monotonic() - started, type(error).__name__))
            raise
        calls.append((time.monotonic() - started, f"HTTP {response.status_code}"))
        return response

    with mock.patch.object(requests, "post", side_effect=recording_post):
        results = adapter.run(partner, time.monotonic() + BUDGET)
    return calls, results


def report(source, seconds, outcomes, limit):
    if not seconds:
        print(f"{source:<11} no calls")
        return
    slow = sum(s > limit for s in seconds)
    p90 = statistics.quantiles(seconds, n=10)[-1] if len(seconds) > 1 else seconds[0]
    print(
        f"{source:<11} {len(seconds):>3} calls  median {statistics.median(seconds):5.2f} s  p90 {p90:5.2f} s  "
        f"max {max(seconds):5.2f} s  over {limit:.1f} s: {slow}  outcomes: {', '.join(sorted(set(outcomes)))}"
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--runs", type=int, default=10)
    parser.add_argument("--vat", default="ATU37301503", help="partner VAT number (default: STRABAG SE)")
    parser.add_argument("--fn", default="88983h", help="partner FN for the Firmenbuch and GISA (default: STRABAG SE)")
    parser.add_argument("--org", default="", help="your organization's VAT number; needed for HFU")
    args = parser.parse_args()

    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    load_env_file(ROOT / ".env")
    partner = Partner(vat_number=args.vat, company_register_number=args.fn, requesting_organization_vat_number=args.org)

    adapters = [ViesAdapter()]
    if args.org:
        adapters.append(HfuAdapter())
    else:
        print("HFU skipped: pass --org <your organization's VAT number>.")
    for adapter, variable in ((FirmenbuchAdapter(), "FIRMENBUCH_API_KEY"), (GisaAdapter(), "GISA_API_KEY")):
        if os.environ.get(variable, "").strip():
            adapters.append(adapter)
        else:
            print(f"{adapter.source} skipped: {variable} is not set.")

    timings = {adapter.source: ([], []) for adapter in adapters}
    for run in range(1, args.runs + 1):
        for adapter in adapters:
            calls, results = timed_run(adapter, partner)
            seconds, outcomes = timings[adapter.source]
            seconds += [s for s, _ in calls]
            outcomes += [o for _, o in calls]
            answer = ", ".join(f"{r.check}={r.result}" for r in results)
            print(f"run {run:>2}  {adapter.source:<11} {' '.join(f'{s:.2f}s' for s, _ in calls) or '-':<20} {answer}")
        time.sleep(PAUSE)

    # What the first attempt may wait in a real check: half of the 8 s budget, less the margin.
    limit = attempt_timeout(time.monotonic() + 8, 1)
    print(f"\nFirst attempt in a real check may wait {limit:.2f} s.\n")
    for source, (seconds, outcomes) in timings.items():
        report(source, seconds, outcomes, limit)


if __name__ == "__main__":
    main()
