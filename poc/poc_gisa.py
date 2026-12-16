#!/usr/bin/env python3
"""POC for REQ-POC-003 (SCRUM-84): live GISA lookups through the real GISA adapter.

Prints what the adapter returns, GISA's raw answers and how long each call took, so the open points in
docs/sources/gisa.md can be settled from real answers: the namespace of the request fields, how GISA writes
an FN, how it answers a search without hits, and how long reading every license takes (SCRUM-100: the adapter
runs as for the web form, without a GISA budget). An FN is looked up in
both spellings, with and without leading zeros ("88983h" and "088983h"), and every FBNummer GISA writes is
listed as it is, for SCRUM-99. The API key is read from GISA_API_KEY or the .env file and is never printed.

Run from the repository root with the project's virtual environment active:

    python poc/poc_gisa.py <FN> [--save <folder>]          e.g. python poc/poc_gisa.py 88983h
    python poc/poc_gisa.py --name "<company name>"
    python poc/poc_gisa.py --gisa <GISA number> [...]     reads single licenses with GetGewerbeV2

--save writes GISA's answers to the FN as test fixtures (tests/fixtures/gisa/README.md): search.xml and one
details_<GISA number>.xml per license, with the API key removed.
"""

import os
import re
import sys
import time
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from checks.results import Partner  # noqa: E402
from checks.sources import gisa, http  # noqa: E402
from checks.sources.bmf import normalize_fn  # noqa: E402

VAT = "ATU00000000"  # not sent to GISA; the adapter needs a partner with some VAT number


def load_env_file(path):
    """KEY=value lines from .env, as config/settings.py reads them; real environment variables win."""
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                key, value = line.split("=", 1)
                os.environ.setdefault(key.strip(), value.strip())


def spellings(fn):
    """The FN without and with leading zeros (6 digits), e.g. "88983h" and "088983h"; once if they're equal."""
    fn = normalize_fn(fn)
    digits, letter = fn[:-1].lstrip("0"), fn[-1:]
    return list(dict.fromkeys([digits + letter, digits.zfill(6) + letter]))


def lookup(partner, key, title, save_to=None):
    """Run the adapter once, recording every GISA call; print the results, timings and raw answers.

    `save_to`: a folder to write the answers to as test fixtures.
    """
    real_post = http.requests.post
    calls = []

    def recording_post(url, **kwargs):
        # Licenses are read in parallel (SCRUM-100), so each call fills its own entry; list.append is thread-safe.
        call = {"action": kwargs["headers"].get("SOAPAction", ""), "data": kwargs.get("data", b"")}
        started = time.monotonic()
        try:
            response = real_post(url, **kwargs)
            call.update(status=response.status_code, content=response.content)
            return response
        finally:
            call["seconds"] = time.monotonic() - started
            calls.append(call)

    with mock.patch.object(http.requests, "post", side_effect=recording_post):
        started = time.monotonic()
        # As for the web form: no GISA budget, only the runner's guard (checks/runner.py).
        results = gisa.GisaAdapter().run(partner, time.monotonic() + 100)
        total = time.monotonic() - started

    print(f"\n######## {title} ({total:.2f} s in all) ########")
    for result in results:
        print(result.to_json())
    for number, call in enumerate(calls, 1):
        operation = call["action"].strip('"').rsplit("/", 1)[-1]
        text = call.get("content", b"").decode("utf-8", errors="replace").replace(key, "<API key>")
        fns = re.findall(r"<(?:\w+:)?FBNummer[^>]*>([^<]*)<", text)
        status = call.get("status", "no answer")
        print(f"\n--- GISA call {number}: {operation} -> HTTP {status}, {call['seconds']:.2f} s")
        if fns:
            print(f"FBNummer as GISA writes it: {fns}")
        print(text[:3000])
    if not calls:
        print("\nGISA was not called (see the result above).")
    if save_to:
        save_fixtures(calls, key, save_to)
    return calls


def save_fixtures(calls, key, folder):
    """Write each answer as search.xml or details_<GISA number>.xml, without the API key."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    for call in calls:
        if call.get("status") != 200:
            continue
        sent = call["data"].decode("utf-8") if isinstance(call["data"], bytes) else call["data"]
        number = re.search(r"<GISAZahl>([^<]*)<", sent)
        name = f"details_{number.group(1)}.xml" if "GetGewerbeV2" in call["action"] and number else "search.xml"
        text = call["content"].decode("utf-8").replace(key, "<API key>")
        (folder / name).write_text(text, encoding="utf-8")
    print(f"\nSaved {len(calls)} answers to {folder}")


def read_licenses(numbers, key):
    """GetGewerbeV2 for each GISA number: the license as the adapter reads it, the raw answer and the timing."""
    today = gisa.today_in_vienna()
    timings = []
    for number in numbers:
        started = time.monotonic()
        try:
            result, _ = gisa._call("GetGewerbeV2", gisa.build_details_request(key, number), time.monotonic() + 8)
        except http.SourceUnavailable as error:
            print(f"\n######## GISA number {number}: unavailable ({error.code}) ########")
            continue
        timings.append(time.monotonic() - started)
        print(f"\n######## GISA number {number} ({timings[-1]:.2f} s) ########")
        print("As the adapter reads it:", gisa.parse_details(result, today) or "not active")
        text = gisa.ET.tostring(result, encoding="unicode").replace(key, "<API key>")
        print(text[:3000])
    if timings:
        average = sum(timings) / len(timings)
        print(f"\nGetGewerbeV2: {len(timings)} calls, slowest {max(timings):.2f} s, average {average:.2f} s")


def main(args):
    # Windows terminals print in cp1252, which has no "→" or other characters GISA may send.
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    load_env_file(ROOT / ".env")
    key = gisa.api_key()
    if not key:
        sys.exit("GISA_API_KEY is not set. Put GISA_API_KEY=<your key> in .env (never commit it).")
    if not args:
        sys.exit(__doc__)
    if args[0] == "--name":
        name = " ".join(args[1:])
        lookup(Partner(vat_number=VAT, company_name=name), key, f"Search by name: {name!r}")
        return
    if args[0] == "--gisa":
        read_licenses(args[1:], key)
        return
    fn = args[0]
    save_to = args[args.index("--save") + 1] if "--save" in args[1:-1] else None
    timings = []
    for number, spelling in enumerate(spellings(fn)):
        partner = Partner(vat_number=VAT, company_register_number=spelling)
        # Saved once: the second spelling gives the same answers.
        calls = lookup(partner, key, f"Search by FN sent as {spelling!r}", save_to if number == 0 else None)
        timings += [c["seconds"] for c in calls if "GetGewerbeV2" in c["action"]]
    if timings:
        average = sum(timings) / len(timings)
        print(f"\nGetGewerbeV2: {len(timings)} calls, slowest {max(timings):.2f} s, average {average:.2f} s")


if __name__ == "__main__":
    main(sys.argv[1:])
