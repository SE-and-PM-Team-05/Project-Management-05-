"""Firmenbuch adapter: is the partner actively in the Austrian company register? (REQ-FUNC-035)

The Firmenbuch HVD web service (SOAP) can't be searched by VAT number, only by FN or by company name
(customer decision 28.11.2026, SRS v2.11):

- FN given: the extract for that FN (AUSZUG_V2_). Active → TRUE; deleted, not found or not a valid FN → FALSE.
- No FN: a name search (SUCHEFIRMA) with the name VIES returned, else the given company name, then the
  extract of each match, all read at the same time (SCRUM-109). Several matches are narrowed by the postcode
  VIES returned. Exactly one active match → TRUE; several → UNKNOWN / AMBIGUOUS_MATCH; none or only deleted
  ones → UNKNOWN / NO_DETAILS_FOUND. A name search never gives FALSE. If one extract can't be read before the
  deadline, the whole check is UNKNOWN / SOURCE_UNAVAILABLE: a partial set of extracts never gives TRUE.

Request and response format follow the service's WSDL (fbw.wsdl): elementFormDefault and
attributeFormDefault are "qualified", so children and attributes are in the operation's namespace.
Responses are read by local names, so a namespace prefix the service chooses doesn't matter.
The details keys are agreed in docs/sources/register-result-details.md.

Confirmed with live answers on 02.12.2026 (SCRUM-80, docs/sources/firmenbuch.md): UMFANG "Kurzinformation"
and SUCHBEREICH "1" work; the service accepts an FN with or without leading zeros, but writes it as "088983h"
in a search and "88983 h" in an extract; an FN that doesn't exist, or whose check letter is wrong, is
answered with a SOAP fault (HTTP 500) saying so. Any other fault or unexpected answer counts as unavailable.
`statusText` (e.g. liquidation) isn't filled yet.
"""

import contextvars
import logging
import os
import re
import time
import xml.etree.ElementTree as ET
from concurrent.futures import FIRST_EXCEPTION, ThreadPoolExecutor, wait
from datetime import datetime
from zoneinfo import ZoneInfo

from ..names import names_match
from ..results import AMBIGUOUS_MATCH, FALSE, NO_DETAILS_FOUND, TRUE, Person, utc_now
from .base import SourceAdapter
from .bmf import is_austrian, normalize_fn
from .http import SourceUnavailable, post_within_budget

logger = logging.getLogger(__name__)

FIRMENBUCH_URL = "https://justizonline.gv.at/jop/api/at.gv.justiz.fbw/ws"
SOAP_NS = "http://schemas.xmlsoap.org/soap/envelope/"
SEARCH_NS = "ns://firmenbuch.justiz.gv.at/Abfrage/SucheFirmaRequest"
EXTRACT_NS = "ns://firmenbuch.justiz.gv.at/Abfrage/v2/AuszugRequest"
# The WSDL has a SOAP 1.1 binding with soapAction="", like the HFU service.
HEADERS = {"Content-Type": "text/xml; charset=utf-8", "SOAPAction": '""'}
# Short extract: current data, enough for name, address, legal form and status.
EXTRACT_SCOPE = "Kurzinformation"
# Search in current company names only.
SEARCH_SCOPE = "1"
# A name search reads the extract of each match (status, postcode), all at once, so this is also the most calls
# in flight for one check. More matches than this are reported as AMBIGUOUS_MATCH right away, so the check
# stays within its 8 s budget (REQ-INT-013).
MAX_EXTRACTS = 5
# The register is Austrian, so the extract's reference day is today in Vienna.
VIENNA = ZoneInfo("Europe/Vienna")
# The service's own fault texts (live answers, SCRUM-80) for an FN it doesn't know and for one that can't exist
# (wrong check letter or too many digits). Both mean "not in the register" for a lookup by FN.
FN_NOT_FOUND_FAULTS = ("Firmenbuchnummer existiert nicht", "Firmenbuchnummer ist ungültig")


# Key under which _extract keeps the people of an extract until the result is built; never in the details.
PEOPLE = "_people"


class FnNotInRegister(Exception):
    """The service answered that the FN isn't in the register (see FN_NOT_FOUND_FAULTS)."""


def api_key():
    """The operator's JustizOnline API key (C8), from the environment only; never logged or stored."""
    return os.environ.get("FIRMENBUCH_API_KEY", "").strip()


# --- Requests ---


def _envelope(namespace, element, fields):
    envelope = ET.Element(f"{{{SOAP_NS}}}Envelope")
    body = ET.SubElement(envelope, f"{{{SOAP_NS}}}Body")
    request = ET.SubElement(body, f"{{{namespace}}}{element}")
    for name, value in fields:
        ET.SubElement(request, f"{{{namespace}}}{name}").text = value
    return ET.tostring(envelope, encoding="unicode")


def build_extract_request(fn, stichtag):
    """AUSZUG_V2_REQUEST for one FN on one day (all three fields are required by the WSDL)."""
    return _envelope(EXTRACT_NS, "AUSZUG_V2_REQUEST", [("FNR", fn), ("STICHTAG", stichtag), ("UMFANG", EXTRACT_SCOPE)])


def build_search_request(name):
    """SUCHEFIRMAREQUEST by company name; the WSDL requires every field, so the unused ones are empty."""
    fields = [
        ("FIRMENWORTLAUT", name),
        ("EXAKTESUCHE", "false"),
        ("SUCHBEREICH", SEARCH_SCOPE),
        ("GERICHT", ""),
        ("RECHTSFORM", ""),
        ("RECHTSEIGENSCHAFT", ""),
        ("ORTNR", ""),
    ]
    return _envelope(SEARCH_NS, "SUCHEFIRMAREQUEST", fields)


def _body_element(content):
    """The first element inside the SOAP Body, or None if the content isn't such an envelope."""
    try:
        body = _child(ET.fromstring(content), "Body")
    except ET.ParseError:
        return None
    return body[0] if body is not None and len(body) else None


def _is_fault(element):
    return element is not None and _local(element.tag) == "Fault"


def _call(soap_xml, expected, key, deadline):
    """POST one request; return (the `expected` response element, UTC time of the answer).

    Raises SourceUnavailable for no answer in time, a rejected key, a SOAP fault or any other answer: only the
    expected element is read, so an unforeseen answer can never look like "not in the register".
    """
    headers = {**HEADERS, "X-API-KEY": key}
    response, queried_at = post_within_budget(
        FIRMENBUCH_URL,
        deadline,
        source="Firmenbuch",
        # SOAP 1.1 sends faults with HTTP 500; the service rejected the request itself, so no retry.
        is_final=lambda reply: _is_fault(_body_element(reply.content)),
        data=soap_xml.encode("utf-8"),
        headers=headers,
    )
    answer = _body_element(response.content)
    if _is_fault(answer):
        reason = _text(_child(answer, "faultstring"))
        if reason.startswith(FN_NOT_FOUND_FAULTS):
            raise FnNotInRegister(reason)
        logger.warning("Firmenbuch returned a SOAP fault (HTTP %s): %s", response.status_code, reason)
        raise SourceUnavailable("SOAP_FAULT")
    if response.status_code != 200:
        raise SourceUnavailable(f"HTTP_{response.status_code}")
    if answer is None or _local(answer.tag) != expected:
        raise SourceUnavailable("INVALID_RESPONSE")
    return answer, queried_at


# --- Reading responses (by local names, see the module docstring) ---


def _local(name):
    return name.rsplit("}", 1)[-1]


def _child(element, name):
    if element is None:
        return None
    return next((c for c in element if _local(c.tag) == name), None)


def _children(element, name):
    return [c for c in element if _local(c.tag) == name] if element is not None else []


def _text(element):
    return (element.text or "").strip() if element is not None else ""


def _attribute(element, name):
    return next((v for k, v in element.attrib.items() if _local(k) == name), None)


def _is_current(entry):
    """An entry of the extract is current unless it says AUFRECHT="false" (ATTRIBUT_Group in the WSDL)."""
    return _attribute(entry, "AUFRECHT") != "false"


def _current(entries):
    """The current entries of one data group, or the last one if none is current (a deleted company)."""
    current = [e for e in entries if _is_current(e)]
    return current or entries[-1:]


def _code_text(element):
    """The readable text of a CODE_TEXT_Typ, e.g. a legal form; its code if there is no text."""
    return _text(_child(element, "TEXT")) or _text(_child(element, "CODE"))


def _address(entry):
    """FI_DKZ03 as one line, e.g. "Hauptstraße 1, 1010 Wien"."""
    lines = [_text(s) for s in _children(entry, "STELLE") if _text(s)]
    if not lines:
        street = " ".join(_text(_child(entry, f)) for f in ("STRASSE", "HAUSNUMMER") if _text(_child(entry, f)))
        door = "/".join(_text(_child(entry, f)) for f in ("STIEGE", "TUERNUMMER") if _text(_child(entry, f)))
        lines = [" ".join(p for p in (street, door) if p)]
    town = " ".join(_text(_child(entry, f)) for f in ("PLZ", "ORT") if _text(_child(entry, f)))
    return ", ".join(p for p in [*lines, town] if p)


def parse_extract(answer, fn):
    """The details of an AUSZUG_V2_RESPONSE, or None if it holds no company (FN not in the register)."""
    company = _child(answer, "FIRMA")
    if company is None:
        return None
    details = {"companyRegisterNumber": normalize_fn(_attribute(answer, "FNR") or fn)}
    names = _current(_children(company, "FI_DKZ02"))
    name = " ".join(_text(b) for b in _children(names[0], "BEZEICHNUNG") if _text(b)) if names else ""
    if name:
        details["registeredName"] = name
    forms = _current(_children(company, "FI_DKZ07"))
    if forms and _code_text(_child(forms[0], "RECHTSFORM")):
        details["legalForm"] = _code_text(_child(forms[0], "RECHTSFORM"))
    addresses = _current(_children(company, "FI_DKZ03"))
    if addresses and _address(addresses[0]):
        details["registeredAddress"] = _address(addresses[0])

    # When a company is deleted, its data carries the number of the entry that deleted it.
    deleted_by = next((v for e in company.iter() if (v := _attribute(e, "MIT_FIRMA_GELOESCHT_DURCH_VNR"))), None)
    details["status"] = "deleted" if deleted_by else "active"
    if deleted_by:
        entry = next((v for v in _children(answer, "VOLLZ") if _text(_child(v, "VNR")) == deleted_by), None)
        if entry is not None and _text(_child(entry, "VOLLZUGSDATUM")):
            details["deletedOn"] = _text(_child(entry, "VOLLZUGSDATUM"))
    return details


def _person_name(person):
    """The name of a natural person (PER with its current PE_DKZ02); "" for a company, e.g. a GmbH as shareholder."""
    names = _current(_children(person, "PE_DKZ02"))
    if not names:
        return ""
    entry = names[0]
    first, last = _text(_child(entry, "VORNAME")), _text(_child(entry, "NACHNAME"))
    if not (first or last or _text(_child(entry, "GEBURTSDATUM"))):
        return ""  # only a BEZEICHNUNG: a legal person
    return _text(_child(entry, "NAME_FORMATIERT")) or " ".join(p for p in (first, last) if p)


def _value(element, name):
    """An attribute of `element`, else the text of its child with that name (both forms are read)."""
    return (_attribute(element, name) or _text(_child(element, name))).strip()


def parse_people(answer):
    """The natural persons with a current function in an AUSZUG_V2_RESPONSE, as Person entries (REQ-FUNC-080).

    Each function (FUN) names its person by PNR and its role by FKENTEXT, e.g. "Geschäftsführer/in"; the person
    (PER with the same PNR) has the name. Only current functions of natural persons are read; dates of birth are
    never read (REQ-COMP-001). Every function is kept (managers, shareholders, partners, board members, …): the
    role in the finding says which one it is.
    """
    persons = {_value(p, "PNR"): _person_name(p) for p in _children(answer, "PER")}
    people = []
    for function in _children(answer, "FUN"):
        if not _is_current(function):
            continue
        name = persons.get(_value(function, "PNR"), "")
        role = _value(function, "FKENTEXT") or _value(function, "FKEN")
        if name and Person(name, role) not in people:
            people.append(Person(name, role))
    return people


def parse_search(answer):
    """The hits of a SUCHEFIRMARESPONSE: companyRegisterNumber, registeredName and legalForm of each."""
    return [
        {
            "companyRegisterNumber": normalize_fn(_text(_child(result, "FNR"))),
            "registeredName": " ".join(_text(n) for n in _children(result, "NAME") if _text(n)),
            "legalForm": _code_text(_child(result, "RECHTSFORM")),
        }
        for result in _children(answer, "ERGEBNIS")
    ]


def postcode_of(address):
    """The postcode of an Austrian address such as "Hauptstraße 1, 1010 Wien": 4 digits before the town."""
    match = re.search(r"\b(\d{4})\s+[^\d,\n]+$", address.strip())
    return match.group(1) if match else ""


def candidate(details):
    """One entry of `candidates` (register-result-details.md); empty values are left out."""
    return {k: details[k] for k in ("companyRegisterNumber", "registeredName", "legalForm") if details.get(k)}


def today_in_vienna():
    return datetime.now(VIENNA).date().isoformat()


def read_people(fn, key, deadline):
    """The people of the company with this FN, or None if the FN isn't in the register (REQ-FUNC-080).

    Used by the sync of the listed companies' people (checks/sync.py). Raises SourceUnavailable like a check.
    """
    try:
        answer, _ = _call(build_extract_request(fn, today_in_vienna()), "AUSZUG_V2_RESPONSE", key, deadline)
    except FnNotInRegister:
        return None
    return parse_people(answer)


class FirmenbuchAdapter(SourceAdapter):
    source = "Firmenbuch"
    checks = ("inCompanyRegister",)
    # Without an FN it searches by the name VIES returns (REQ-FUNC-035, REQ-FUNC-039).
    depends_on = ("VIES",)

    def applies_to(self, partner):
        return is_austrian(partner)

    def pass_on(self, results):
        """The FN of the one active company found, for BMF and GISA (SCRUM-96); nothing when it's unclear."""
        [result] = results
        if result.result == TRUE:
            return {"firmenbuch_fn": result.details.get("companyRegisterNumber", "")}
        return {}

    def run(self, partner, deadline):
        key = api_key()
        if not key:
            return self.unavailable("NOT_CONFIGURED")
        try:
            if partner.company_register_number:
                return [self._by_fn(normalize_fn(partner.company_register_number), key, deadline)]
            return [self._by_name(partner, key, deadline)]
        except SourceUnavailable as error:
            return self.unavailable(error.code)

    def _extract(self, fn, key, deadline):
        """The extract's details, or None if the FN isn't in the register; and the time of the answer."""
        request = build_extract_request(fn, today_in_vienna())
        try:
            answer, queried_at = _call(request, "AUSZUG_V2_RESPONSE", key, deadline)
        except FnNotInRegister:
            return None, utc_now()
        details = parse_extract(answer, fn)
        if details is not None:
            # Kept apart from the details until the result is built (_with_people); never stored as they are.
            details[PEOPLE] = parse_people(answer)
        return details, queried_at

    def _read_extracts(self, hits, key, deadline):
        """The extract details of every hit, read at the same time, in the order of `hits` (companies the register
        doesn't know are left out); and the time of the last answer.

        Each call keeps its own retry and the deadline (post_within_budget). Raises SourceUnavailable if one
        extract can't be read before `deadline`, so a partial set never decides the result (REQ-REL-003).
        """
        pool = ThreadPoolExecutor(max_workers=len(hits), thread_name_prefix="firmenbuch")
        try:
            # Each call runs in its own copy of this thread's context, so the request ID reaches its log lines
            # (REQ-OBS-001).
            futures = [
                pool.submit(contextvars.copy_context().run, self._extract, hit["companyRegisterNumber"], key, deadline)
                for hit in hits
            ]
            # FIRST_EXCEPTION: one extract that can't be read makes the set unusable, so stop waiting for the others.
            _, pending = wait(futures, timeout=max(deadline - time.monotonic(), 0), return_when=FIRST_EXCEPTION)
        finally:
            # Calls still running end by the deadline on their own; the ones not started yet are dropped.
            pool.shutdown(wait=False, cancel_futures=True)
        for future in futures:
            if future.done() and future.exception() is not None:
                raise future.exception()  # e.g. SourceUnavailable("TIMEOUT"), the first one in the order of the hits
        if pending:
            raise SourceUnavailable("TIMEOUT")
        answers = [future.result() for future in futures]
        return [details for details, _ in answers if details is not None], max(at for _, at in answers)

    def _by_fn(self, fn, key, deadline):
        details, queried_at = self._extract(fn, key, deadline)
        if details is None:
            # Not in the register: FALSE without details (register-result-details.md).
            return self.result("inCompanyRegister", FALSE, queried_at)
        details["matchedBy"] = "companyRegisterNumber"
        value = TRUE if details["status"] == "active" else FALSE
        return self._with_people(value, queried_at, details)

    def _by_name(self, partner, key, deadline):
        name, matched_by = (partner.vies_name, "viesName") if partner.vies_name else (partner.company_name, "name")
        if not name:
            return self.unknown("inCompanyRegister", NO_DETAILS_FOUND)
        answer, queried_at = _call(build_search_request(name), "SUCHEFIRMARESPONSE", key, deadline)
        # The search is not exact, so keep only the hits whose name matches by the rules of nameMatchesVat.
        hits = [h for h in parse_search(answer) if names_match(name, h["registeredName"])]
        if not hits:
            # A name search never says "not registered" (REQ-FUNC-035).
            return self.unknown("inCompanyRegister", NO_DETAILS_FOUND, queried_at)
        if len(hits) > MAX_EXTRACTS:
            # Too many to read each extract within the time budget: unclear without narrowing.
            candidates = [candidate(h) for h in hits]
            return self.unknown("inCompanyRegister", AMBIGUOUS_MATCH, queried_at, {"candidates": candidates})

        # Each match's extract gives its status and postcode (the search result has neither); read all at once, so
        # a large name search still fits the budget (SCRUM-109).
        found, queried_at = self._read_extracts(hits, key, deadline)
        # Several matches: keep those with the postcode VIES returned, unless none has it (REQ-FUNC-035).
        postcode = postcode_of(partner.vies_address)
        if len(found) > 1 and postcode:
            same_postcode = [d for d in found if postcode_of(d.get("registeredAddress", "")) == postcode]
            found = same_postcode or found
        active = [d for d in found if d["status"] == "active"]
        if not active:
            # Only deleted matches: still not a "not registered" for this partner.
            return self.unknown("inCompanyRegister", NO_DETAILS_FOUND, queried_at)
        if len(active) > 1:
            candidates = [candidate(d) for d in active]
            return self.unknown("inCompanyRegister", AMBIGUOUS_MATCH, queried_at, {"candidates": candidates})
        details = {**active[0], "matchedBy": matched_by}
        return self._with_people(TRUE, queried_at, details)

    def _with_people(self, value, queried_at, details):
        """The result for one company found, with the people of its extract for the risk findings (REQ-FUNC-080)."""
        people = details.pop(PEOPLE, [])
        return self.result("inCompanyRegister", value, queried_at, details=details, people=people)
