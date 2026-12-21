"""GISA adapter: which business licenses does the partner hold, and who is responsible? (REQ-FUNC-036)

GISA's public interface V2 (SOAP 1.1, BMWET) can't be searched by VAT number, only by FN, company name or
GISA number (interface documentation V2, SearchPersonJur). So, like the Firmenbuch check:

- FN given: SearchPersonJur by FN, then GetGewerbeV2 for every license found, which gives the license's status,
  dates and responsible person. At least one active license → TRUE; none, or not in GISA at all → FALSE.
  Licenses found only under another FN → UNKNOWN / NO_DETAILS_FOUND, never FALSE.
- No FN: SearchPersonJur by the name VIES returned, else by the given company name. A match by name is never
  definite (SRS UC-04, 5c): UNKNOWN / AMBIGUOUS_MATCH with the licenses found, so a person can judge; no
  match → UNKNOWN / NO_DETAILS_FOUND. A name search never gives FALSE.

Every license is listed with its status (active, ended, dormant); the user judges whether they fit the work
(customer decision 03.12.2026, SCRUM-100). The result is never based on a partial list: the licenses are read
PARALLEL_DETAILS at a time, within GISA's quota (DETAILS_PER_MINUTE), and if they can't all be read before the
deadline (a synchronous API check keeps its 8 s budget, REQ-INT-013), they are listed from the search answer
alone and the result is UNKNOWN. Checks from the web form have no GISA budget (checks/runner.py).

One GISA entry ("Gewerbe", with its own GISA number) is one license. A license is active unless it has ended
(EndigungDatum on or before today) or is dormant (Ruhend/IstRuhend). The responsible person is the current
commercial manager (gewerberechtlicher Geschäftsführer); without one, a natural person who holds the license
exercises it personally and is named instead.

Request and response format follow the service's WSDL and XSDs (GisaPublicV2.svc?SingleWSDL). Responses are
read by local names, so namespace prefixes don't matter. The details keys are agreed in
docs/sources/register-result-details.md.

Confirmed with live answers on 02.12.2026 (SCRUM-84, docs/sources/gisa.md): the fields inside `input` are sent
without a namespace; GISA finds an FN with or without leading zeros but writes it as "034160k"; an answer
without problems has no Returncode at all, and a search without hits is an empty GewerbeListe.
"""

import contextvars
import logging
import os
import threading
import time
import xml.etree.ElementTree as ET
from collections import deque
from concurrent.futures import FIRST_EXCEPTION, ThreadPoolExecutor, wait
from datetime import datetime
from zoneinfo import ZoneInfo

from ..names import names_match
from ..results import AMBIGUOUS_MATCH, FALSE, NO_DETAILS_FOUND, TRUE, Person
from .base import SourceAdapter
from .bmf import is_austrian, normalize_fn
from .http import SourceUnavailable, post_within_budget

logger = logging.getLogger(__name__)

CHECK = "inBusinessLicenseRegister"
GISA_URL = "https://www.gisa.gv.at/gisa-svc-public/GisaPublicV2.svc/soap"
SOAP_NS = "http://schemas.xmlsoap.org/soap/envelope/"
# Namespace of the operation elements and their `input` (xsd0).
SERVICE_NS = "http://gisa.wien.gv.at/public_svc/V2"
# Namespace of the fields inside `input` (xsd3 has no target namespace); none, confirmed live (SCRUM-84).
INPUT_NS = ""
ACTION = SERVICE_NS + "/IGisaPublic/"
# Each license is read with its own GetGewerbeV2 call (up to 0.83 s live, SCRUM-84), this many at a time. A large
# builder has about 55 licenses (PORR Bau GmbH), so reading them one by one would take about 46 s.
PARALLEL_DETAILS = 5
# GISA allows 200 GetGewerbeV2 calls per minute per API key, retries included. The count is kept per process, so by
# default each gunicorn process (WEB_CONCURRENCY, gunicorn.conf.py) gets an equal share. With several instances,
# set GISA_DETAILS_PER_MINUTE to 200 / (instances × processes) (docs/capacity.md).
QUOTA_PER_MINUTE = 200


def details_per_minute(environ=os.environ):
    """GISA_DETAILS_PER_MINUTE if set, else this process's share of the key's quota: 200 / WEB_CONCURRENCY."""
    if environ.get("GISA_DETAILS_PER_MINUTE"):
        return int(environ["GISA_DETAILS_PER_MINUTE"])
    return QUOTA_PER_MINUTE // max(int(environ.get("WEB_CONCURRENCY") or 2), 1)


DETAILS_PER_MINUTE = details_per_minute()
# Each GISA call, including its one retry, gets at most this long, also when the check itself has no budget.
CALL_BUDGET = 8.0
# Reading stops this long before the deadline, so the adapter answers before the runner cuts it off.
DEADLINE_MARGIN = 0.3
# GISA is Austrian, so "today" for an end date is today in Vienna.
VIENNA = ZoneInfo("Europe/Vienna")
# Meldung code for an unknown or expired API key (interface documentation V2, error codes).
INVALID_KEY_CODE = "300"


def api_key():
    """The operator's GISA API key (C8), from the environment only; never logged or stored."""
    return os.environ.get("GISA_API_KEY", "").strip()


# --- Requests ---


def _envelope(operation, fields):
    """A SOAP 1.1 envelope for one operation; the fields go inside its `input`, in the order the XSD gives."""
    envelope = ET.Element(f"{{{SOAP_NS}}}Envelope")
    body = ET.SubElement(envelope, f"{{{SOAP_NS}}}Body")
    request = ET.SubElement(body, f"{{{SERVICE_NS}}}{operation}")
    data = ET.SubElement(request, f"{{{SERVICE_NS}}}input")
    for name, value in fields:
        ET.SubElement(data, f"{{{INPUT_NS}}}{name}" if INPUT_NS else name).text = value
    return ET.tostring(envelope, encoding="unicode")


def build_search_request(key, fn="", name=""):
    """SearchPersonJur by FN or by name: current licenses only, no phonetic search, no foreign intermediaries."""
    fields = [("Apikey", key)]
    if fn:
        fields.append(("Firmenbuchnummer", fn))
    if name:
        fields.append(("Name", name))
    fields += [("SearchAuslVermittler", "false"), ("SearchHistorisch", "false"), ("SearchPhonetisch", "false")]
    return _envelope("SearchPersonJur", fields)


def build_details_request(key, gisa_number):
    """GetGewerbeV2 for one license by its GISA number."""
    return _envelope("GetGewerbeV2", [("Apikey", key), ("GISAZahl", gisa_number)])


# --- Reading responses (by local names, see the module docstring) ---


def _local(name):
    return name.rsplit("}", 1)[-1]


def _child(element, *path):
    """The first descendant along `path` of local names, or None."""
    for name in path:
        if element is None:
            return None
        element = next((c for c in element if _local(c.tag) == name), None)
    return element


def _children(element, name):
    return [c for c in element if _local(c.tag) == name] if element is not None else []


def _text(element, *path):
    found = _child(element, *path) if path else element
    return (found.text or "").strip() if found is not None else ""


def _body_element(content):
    """The first element inside the SOAP Body, or None if the content isn't such an envelope."""
    try:
        body = _child(ET.fromstring(content), "Body")
    except ET.ParseError:
        return None
    return body[0] if body is not None and len(body) else None


def _is_fault(element):
    return element is not None and _local(element.tag) == "Fault"


def _call(operation, soap_xml, deadline, before_retry=None):
    """POST one request within CALL_BUDGET and `deadline`; return (the operation's result element, UTC time).

    Raises SourceUnavailable for no answer in time, a SOAP fault, Returncode ERROR or any other answer: only the
    expected result is read, so an unforeseen answer can never look like "no licenses".
    """
    response, queried_at = post_within_budget(
        GISA_URL,
        min(deadline, time.monotonic() + CALL_BUDGET),
        before_retry=before_retry,
        source="GISA",
        # SOAP 1.1 sends faults with HTTP 500; the service rejected the request itself, so no retry.
        is_final=lambda reply: _is_fault(_body_element(reply.content)),
        data=soap_xml.encode("utf-8"),
        headers={"Content-Type": "text/xml; charset=utf-8", "SOAPAction": f'"{ACTION}{operation}"'},
    )
    answer = _body_element(response.content)
    if _is_fault(answer):
        logger.warning("GISA returned a SOAP fault (HTTP %s): %s", response.status_code, _text(answer, "faultstring"))
        raise SourceUnavailable("SOAP_FAULT")
    if response.status_code != 200:
        raise SourceUnavailable(f"HTTP_{response.status_code}")
    result = _child(answer, f"{operation}Result") if answer is not None else None
    if answer is None or _local(answer.tag) != f"{operation}Response" or result is None:
        raise SourceUnavailable("INVALID_RESPONSE")
    # A real answer without problems has neither a Returncode nor a Meldung (live answers, SCRUM-84). A Returncode
    # other than OK, or any Meldung without a Returncode, means GISA couldn't answer: never read it as "no licenses".
    returncode = _text(result, "Returncode")
    codes = [_text(m, "Code") for m in _children(_child(result, "MeldungListe"), "Meldung")]
    if returncode not in ("", "OK") or (not returncode and codes) or INVALID_KEY_CODE in codes:
        logger.warning("GISA %s answered %s: codes %s", operation, returncode or "without Returncode", codes)
        raise SourceUnavailable("INVALID_API_KEY" if INVALID_KEY_CODE in codes else "GISA_ERROR")
    return result, queried_at


def parse_search(result):
    """The licenses of a SearchPersonJur result: GISA number, holder's FN and name, code and wording of each."""
    hits = []
    for entry in _children(_child(result, "GewerbeListe"), "Gewerbe"):
        holder = _child(entry, "InhaberDaten", "Inhaber", "JurPerson")
        license_ = _child(entry, "BerechtigungDaten", "Berechtigung")
        hits.append(
            {
                "gisaNumber": _text(entry, "GISAZahl"),
                "companyRegisterNumber": normalize_fn(_text(holder, "FBNummer")),
                "holderName": _text(holder, "Firmenname"),
                "licenseCode": _text(license_, "GewerbeSchluessel"),
                "name": _text(license_, "Wortlaut"),
            }
        )
    return [hit for hit in hits if hit["gisaNumber"]]


def _date(value):
    """The date part of an xs:dateTime such as "2019-05-02T00:00:00"."""
    return value[:10]


def _has_ended(element, today):
    end = _date(_text(element, "EndigungDatum"))
    return bool(end) and end <= today


def _person_name(person):
    """A natural person as GISA writes it: titles, first name, family name, then post-nominal titles."""
    name = " ".join(_text(person, f) for f in ("Titel", "Vorname", "Familienname") if _text(person, f))
    after = _text(person, "NachTitel")
    return f"{name}, {after}" if name and after else name


# Roles of the responsible person, as GISA's terms, for the risk findings (REQ-FUNC-080).
MANAGER_ROLE = "gewerberechtliche/r Geschäftsführer/in"
HOLDER_ROLE = "Gewerbeinhaber/in"
# Key under which _read_licenses keeps a license's responsible Person until the result is built.
RESPONSIBLE = "_responsible"


def responsible(gewerbe, today):
    """The first manager whose appointment hasn't ended; without one, the holder if it is a natural person.

    Returned as a Person with GISA's role, or None. All managers are looked at, the current one and those under
    Historie, in any order, so a former manager listed first never hides the current one.
    """
    data = _child(gewerbe, "GeschaeftsfuehrerDaten")
    managers = _children(data, "Geschaeftsfuehrer") + _children(_child(data, "Historie"), "Geschaeftsfuehrer")
    for manager in managers:
        name = _person_name(_child(manager, "NatPerson"))
        if name and not _has_ended(manager, today):
            return Person(name, MANAGER_ROLE)
    name = _person_name(_child(gewerbe, "InhaberDaten", "Inhaber", "NatPerson"))
    return Person(name, HOLDER_ROLE) if name else None


def responsible_person(gewerbe, today):
    """The name of the responsible person (see `responsible`), or ""."""
    person = responsible(gewerbe, today)
    return person.name if person else ""


ACTIVE, ENDED, DORMANT = "active", "ended", "dormant"


def license_status(license_, today):
    """ENDED, DORMANT or ACTIVE for one Berechtigung of a GetGewerbeV2 result."""
    if _has_ended(license_, today):
        return ENDED
    # IstRuhend is an xs:boolean, which may be written "true" or "1".
    if _text(license_, "Ruhend", "IstRuhend") in ("true", "1"):
        return DORMANT
    return ACTIVE


def parse_details(result, today):
    """One license from a GetGewerbeV2 result as a `licenses` entry with its status, or None if it has none."""
    gewerbe = _child(result, "Gewerbe")
    license_ = _child(gewerbe, "BerechtigungDaten", "Berechtigung")
    if license_ is None:
        return None
    status = license_status(license_, today)
    entry = {
        "gisaNumber": _text(gewerbe, "GISAZahl"),
        "licenseCode": _text(license_, "GewerbeSchluessel"),
        "name": _text(license_, "Wortlaut"),
        "status": status,
        "responsiblePerson": responsible_person(gewerbe, today),
        "activeSince": _date(_text(license_, "RechtswirksamAb")),
        "endedOn": _date(_text(license_, "EndigungDatum")) if status == ENDED else "",
    }
    # Empty values are left out (register-result-details.md).
    return {key: value for key, value in entry.items() if value}


def split_people(licenses):
    """Take the responsible people out of the license entries; return them once each, in the order found."""
    people = []
    for entry in licenses:
        person = entry.pop(RESPONSIBLE, None)
        if person and person not in people:
            people.append(person)
    return people


def holder(hit):
    """Who holds a license found by name, so a person can tell several companies apart (AMBIGUOUS_MATCH)."""
    entry = {"companyRegisterNumber": hit["companyRegisterNumber"], "registeredName": hit["holderName"]}
    return {key: value for key, value in entry.items() if value}


def search_entry(hit):
    """A `licenses` entry from the search answer alone (no responsible person or start date)."""
    return {key: hit[key] for key in ("gisaNumber", "licenseCode", "name") if hit[key]}


class OutOfTime(Exception):
    """Not every license could be read before the deadline; never a sign that GISA is down."""


class CallQuota:
    """At most `per_minute` calls in any 60 s, shared by all threads of this process (GISA's quota)."""

    def __init__(self, per_minute):
        self.per_minute = per_minute
        self.calls = deque()
        self.lock = threading.Lock()

    def take(self, deadline):
        """Wait for a free call; False if there is none before `deadline` (a time.monotonic() value)."""
        while True:
            with self.lock:
                now = time.monotonic()
                while self.calls and self.calls[0] <= now - 60:
                    self.calls.popleft()
                if len(self.calls) < self.per_minute:
                    self.calls.append(now)
                    return True
                free_at = self.calls[0] + 60
            if free_at >= deadline:
                return False
            time.sleep(free_at - now)


DETAILS_QUOTA = CallQuota(DETAILS_PER_MINUTE)


def today_in_vienna():
    return datetime.now(VIENNA).date().isoformat()


class GisaAdapter(SourceAdapter):
    source = "GISA"
    checks = (CHECK,)
    # Without an FN it searches by the FN the Firmenbuch found, else by the VIES name (REQ-FUNC-036, SCRUM-96).
    depends_on = ("VIES", "Firmenbuch")

    def applies_to(self, partner):
        return is_austrian(partner)

    def run(self, partner, deadline):
        key = api_key()
        if not key:
            return self.unavailable("NOT_CONFIGURED")
        try:
            if partner.fn:
                return [self._by_fn(normalize_fn(partner.fn), key, deadline)]
            return [self._by_name(partner, key, deadline)]
        except SourceUnavailable as error:
            return self.unavailable(error.code)

    def _read_licenses(self, hits, key, deadline, with_holder=False):
        """Every license among `hits` read with GetGewerbeV2, PARALLEL_DETAILS at a time, in the order found;
        and the time of the last answer. `with_holder` adds each license's holder (name search).

        Returns (None, None) if not all could be read before `deadline`, so a partial list is never used.
        Raises SourceUnavailable if GISA fails to answer one of them.
        """
        today = today_in_vienna()
        stop = deadline - DEADLINE_MARGIN

        def read(hit):
            if not DETAILS_QUOTA.take(stop):
                raise OutOfTime
            try:
                # The retry needs a call of the quota too (GISA counts every call).
                result, answered_at = _call(
                    "GetGewerbeV2",
                    build_details_request(key, hit["gisaNumber"]),
                    stop,
                    before_retry=lambda: DETAILS_QUOTA.take(stop),
                )
            except SourceUnavailable as error:
                if error.code == "TIMEOUT" and time.monotonic() >= stop - DEADLINE_MARGIN:
                    raise OutOfTime from error  # the check's deadline cut the call short, not GISA
                raise
            entry = parse_details(result, today)
            if entry:
                entry |= holder(hit) if with_holder else {}
                person = responsible(_child(result, "Gewerbe"), today)
                if person:
                    # Kept apart from the details until the result is built (split_people); never stored as it is.
                    entry[RESPONSIBLE] = person
            return entry, answered_at

        pool = ThreadPoolExecutor(max_workers=PARALLEL_DETAILS, thread_name_prefix="gisa")
        try:
            # Each call runs in a copy of this thread's context, so the request ID reaches its log lines (REQ-OBS-001).
            futures = [pool.submit(contextvars.copy_context().run, read, hit) for hit in hits]
            # FIRST_EXCEPTION: one license GISA can't answer makes the whole list unusable, so stop at once instead of
            # waiting for the others; a hanging GISA otherwise held a web check for 11 rounds × 8 s (review of #85).
            _, pending = wait(futures, timeout=max(stop - time.monotonic(), 0), return_when=FIRST_EXCEPTION)
            failures = [f.exception() for f in futures if f.done() and f.exception() is not None]
        finally:
            # Calls still running end by `stop` on their own; the ones not started yet are dropped.
            pool.shutdown(wait=False, cancel_futures=True)
        for error in failures:
            if not isinstance(error, OutOfTime):
                raise error  # e.g. SourceUnavailable: GISA failed to answer one of them
        if pending or failures:
            return None, None
        answers = [f.result() for f in futures]
        licenses = [entry for entry, _ in answers if entry is not None]
        return licenses, max(answered_at for _, answered_at in answers)

    def _by_fn(self, fn, key, deadline):
        result, queried_at = _call("SearchPersonJur", build_search_request(key, fn=fn), deadline)
        found = parse_search(result)
        if not found:
            # Not in GISA at all: FALSE, `licenses` empty and no `matchedBy` (register-result-details.md).
            return self.result(CHECK, FALSE, queried_at, details={"licenses": []})
        # Keep only licenses of this FN, in case GISA's search is not exact.
        hits = [h for h in found if not h["companyRegisterNumber"] or h["companyRegisterNumber"] == fn]
        if not hits:
            # GISA found licenses, but none under this FN (e.g. one with a court suffix or a typo in its answer),
            # so this is never FALSE.
            return self.unknown(CHECK, NO_DETAILS_FOUND, queried_at)
        licenses, answered_at = self._read_licenses(hits, key, deadline)
        if licenses is None:
            # Not all could be read in time (synchronous API check): listed from the search answer for a person
            # to check, but never a TRUE or FALSE from a partial list.
            details = {"matchedBy": "companyRegisterNumber", "licenses": [search_entry(h) for h in hits]}
            return self.unknown(CHECK, NO_DETAILS_FOUND, queried_at, details)
        people = split_people(licenses)
        active = any(lic.get("status") == ACTIVE for lic in licenses)
        details = {"matchedBy": "companyRegisterNumber", "licenses": licenses}
        return self.result(CHECK, TRUE if active else FALSE, answered_at, details=details, people=people)

    def _by_name(self, partner, key, deadline):
        name = partner.vies_name or partner.company_name
        if not name:
            return self.unknown(CHECK, NO_DETAILS_FOUND)
        result, queried_at = _call("SearchPersonJur", build_search_request(key, name=name), deadline)
        # The search is not exact, so keep only holders whose name matches by the rules of nameMatchesVat.
        hits = [h for h in parse_search(result) if names_match(name, h["holderName"])]
        if not hits:
            # A name search never says "no licenses" (SRS UC-04, 5c).
            return self.unknown(CHECK, NO_DETAILS_FOUND, queried_at)
        licenses, answered_at = self._read_licenses(hits, key, deadline, with_holder=True)
        if licenses is not None:
            # Licenses found by name may belong to another company, so their people never reach a finding.
            split_people(licenses)
        if licenses is None:
            licenses = [search_entry(h) | holder(h) for h in hits]
        if not licenses:
            return self.unknown(CHECK, NO_DETAILS_FOUND, answered_at or queried_at)
        return self.unknown(
            CHECK, AMBIGUOUS_MATCH, answered_at or queried_at, {"matchedBy": "name", "licenses": licenses}
        )
