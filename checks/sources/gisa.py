"""GISA adapter: does the partner hold active business licenses, and who is responsible? (REQ-FUNC-036)
Does it hold all the licenses the caller asked for? (REQ-FUNC-037)

GISA's public interface V2 (SOAP 1.1, BMWET) can't be searched by VAT number, only by FN, company name or
GISA number (interface documentation V2, SearchPersonJur). So, like the Firmenbuch check:

- FN given: SearchPersonJur by FN, then GetGewerbeV2 for each license found, which gives the license's dates
  and its responsible person. At least one active license → TRUE; none, or not in GISA at all → FALSE. Licenses
  found only under another FN, or more than MAX_DETAILS → UNKNOWN / NO_DETAILS_FOUND, never FALSE.
- No FN: SearchPersonJur by the name VIES returned, else by the given company name. A match by name is never
  definite (SRS UC-04, 5c): UNKNOWN / AMBIGUOUS_MATCH with the licenses found, so a person can judge; no
  match → UNKNOWN / NO_DETAILS_FOUND. A name search never gives FALSE.

hasRequiredLicenses is decided from the same licenses, without another call: without requiredLicenseCodes it
is NOT_APPLICABLE; when inBusinessLicenseRegister is TRUE or FALSE, it is TRUE only if every requested code is
among the active licenses, otherwise FALSE naming the missing ones; when inBusinessLicenseRegister is UNKNOWN,
it is UNKNOWN for the same reason, because a missing license can't be told from one GISA didn't show.

One GISA entry ("Gewerbe", with its own GISA number) is one license. A license counts as active unless it has
ended (EndigungDatum on or before today) or is dormant (Ruhend/IstRuhend). The responsible person is the
current commercial manager (gewerberechtlicher Geschäftsführer); without one, a natural person who holds the
license exercises it personally and is named instead.

Request and response format follow the service's WSDL and XSDs (GisaPublicV2.svc?SingleWSDL). Responses are
read by local names, so namespace prefixes don't matter. The details keys are agreed in
docs/sources/register-result-details.md.

Confirmed with live answers on 02.12.2026 (SCRUM-84, docs/sources/gisa.md): the fields inside `input` are sent
without a namespace; GISA finds an FN with or without leading zeros but writes it as "034160k"; an answer
without problems has no Returncode at all, and a search without hits is an empty GewerbeListe.
"""

import logging
import os
import xml.etree.ElementTree as ET
from datetime import datetime
from zoneinfo import ZoneInfo

from ..names import names_match
from ..results import AMBIGUOUS_MATCH, FALSE, NO_DETAILS_FOUND, NOT_APPLICABLE, TRUE, UNKNOWN, CheckResult
from .base import SourceAdapter
from .bmf import is_austrian, normalize_fn
from .http import SourceUnavailable, post_within_budget

logger = logging.getLogger(__name__)

CHECK = "inBusinessLicenseRegister"
REQUIRED_CHECK = "hasRequiredLicenses"
GISA_URL = "https://www.gisa.gv.at/gisa-svc-public/GisaPublicV2.svc/soap"
SOAP_NS = "http://schemas.xmlsoap.org/soap/envelope/"
# Namespace of the operation elements and their `input` (xsd0).
SERVICE_NS = "http://gisa.wien.gv.at/public_svc/V2"
# Namespace of the fields inside `input` (xsd3 has no target namespace); none, confirmed live (SCRUM-84).
INPUT_NS = ""
ACTION = SERVICE_NS + "/IGisaPublic/"
# Each license found is read with its own GetGewerbeV2 call, one after another. With more licenses than this,
# none is read, so the check stays within its 8 s budget (REQ-INT-013): they are listed from the search answer
# alone (no responsible person or start date, dormant ones not left out) and the result is UNKNOWN, never a
# TRUE from a partial list. Same as MAX_EXTRACTS in firmenbuch.py. Live (SCRUM-84) a search took up to 0.9 s and
# a GetGewerbeV2 call up to 0.83 s, so 5 calls fit within the budget and more would not leave room for a retry.
MAX_DETAILS = 5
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


def _call(operation, soap_xml, deadline):
    """POST one request; return (the operation's result element, UTC time of the answer).

    Raises SourceUnavailable for no answer in time, a SOAP fault, Returncode ERROR or any other answer: only the
    expected result is read, so an unforeseen answer can never look like "no licenses".
    """
    response, queried_at = post_within_budget(
        GISA_URL,
        deadline,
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


def same_fn(a, b):
    """Whether two FNs are the same: GISA writes "034160k", the input may be "34160k" (live answers, SCRUM-84).

    Leading zeros don't count, as in the Firmenbuch adapter (register_fn); SCRUM-99 makes all sources compare
    FNs the same way.
    """
    return normalize_fn(a).lstrip("0") == normalize_fn(b).lstrip("0")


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


def responsible_person(gewerbe, today):
    """The first manager whose appointment hasn't ended; without one, the holder if it is a natural person.

    All managers are looked at, the current one and those under Historie, in any order, so a former manager
    listed first never hides the current one.
    """
    data = _child(gewerbe, "GeschaeftsfuehrerDaten")
    managers = _children(data, "Geschaeftsfuehrer") + _children(_child(data, "Historie"), "Geschaeftsfuehrer")
    for manager in managers:
        name = _person_name(_child(manager, "NatPerson"))
        if name and not _has_ended(manager, today):
            return name
    return _person_name(_child(gewerbe, "InhaberDaten", "Inhaber", "NatPerson"))


def parse_details(result, today):
    """One license from a GetGewerbeV2 result as a `licenses` entry, or None if it isn't active today."""
    gewerbe = _child(result, "Gewerbe")
    license_ = _child(gewerbe, "BerechtigungDaten", "Berechtigung")
    # IstRuhend is an xs:boolean, which may be written "true" or "1".
    if license_ is None or _has_ended(license_, today) or _text(license_, "Ruhend", "IstRuhend") in ("true", "1"):
        return None
    entry = {
        "gisaNumber": _text(gewerbe, "GISAZahl"),
        "licenseCode": _text(license_, "GewerbeSchluessel"),
        "name": _text(license_, "Wortlaut"),
        "responsiblePerson": responsible_person(gewerbe, today),
        "activeSince": _date(_text(license_, "RechtswirksamAb")),
    }
    # Empty values are left out (register-result-details.md).
    return {key: value for key, value in entry.items() if value}


def holder(hit):
    """Who holds a license found by name, so a person can tell several companies apart (AMBIGUOUS_MATCH)."""
    entry = {"companyRegisterNumber": hit["companyRegisterNumber"], "registeredName": hit["holderName"]}
    return {key: value for key, value in entry.items() if value}


def search_entry(hit):
    """A `licenses` entry from the search answer alone (no responsible person or start date)."""
    return {key: hit[key] for key in ("gisaNumber", "licenseCode", "name") if hit[key]}


def _code(code):
    """A license code for comparing: case and surrounding spaces don't matter (register-result-details.md)."""
    return code.strip().casefold()


def missing_codes(required, licenses):
    """The requested codes, as the caller sent them, that none of the active `licenses` has."""
    held = {_code(lic.get("licenseCode", "")) for lic in licenses}
    return [code for code in required if _code(code) not in held]


def today_in_vienna():
    return datetime.now(VIENNA).date().isoformat()


class GisaAdapter(SourceAdapter):
    source = "GISA"
    checks = (CHECK, REQUIRED_CHECK)
    # Without an FN it searches by the FN the Firmenbuch found, else by the VIES name (REQ-FUNC-036, SCRUM-96).
    depends_on = ("VIES", "Firmenbuch")

    def applies_to(self, partner):
        return is_austrian(partner)

    def run(self, partner, deadline):
        key = api_key()
        if not key:
            register = self.unavailable("NOT_CONFIGURED")[0]
        else:
            try:
                if partner.fn:
                    register = self._by_fn(normalize_fn(partner.fn), key, deadline)
                else:
                    register = self._by_name(partner, key, deadline)
            except SourceUnavailable as error:
                register = self.unavailable(error.code)[0]
        return [register, self._required(partner.required_license_codes, register)]

    def _required(self, required, register):
        """hasRequiredLicenses (REQ-FUNC-037), from the inBusinessLicenseRegister result; no further call."""
        if not required:
            # Without requested codes the check doesn't apply, even when GISA is down.
            return CheckResult(REQUIRED_CHECK, NOT_APPLICABLE, self.source)
        moment = register.data_timestamp
        if register.result == UNKNOWN:
            # A license GISA didn't show can't be called missing; SOURCE_UNAVAILABLE keeps its error code.
            details = register.details if list(register.details) == ["error"] else None
            return self.unknown(REQUIRED_CHECK, register.reason, moment, details)
        missing = missing_codes(required, register.details.get("licenses", []))
        details = {"requiredLicenseCodes": list(required), "missingLicenseCodes": missing}
        return self.result(REQUIRED_CHECK, FALSE if missing else TRUE, moment, details=details)

    def _active_licenses(self, hits, key, deadline, with_holder=False):
        """The active licenses among `hits` (at most MAX_DETAILS), each read with GetGewerbeV2; and the time of
        the last answer. `with_holder` adds each license's holder (name search).
        """
        today = today_in_vienna()
        licenses, queried_at = [], None
        for hit in hits:
            result, queried_at = _call("GetGewerbeV2", build_details_request(key, hit["gisaNumber"]), deadline)
            entry = parse_details(result, today)
            if entry is not None:
                licenses.append(entry | (holder(hit) if with_holder else {}))
        return licenses, queried_at

    def _by_fn(self, fn, key, deadline):
        result, queried_at = _call("SearchPersonJur", build_search_request(key, fn=fn), deadline)
        found = parse_search(result)
        if not found:
            # Not in GISA at all: FALSE, `licenses` empty and no `matchedBy` (register-result-details.md).
            return self.result(CHECK, FALSE, queried_at, details={"licenses": []})
        # Keep only licenses of this FN, in case GISA's search is not exact.
        hits = [h for h in found if not h["companyRegisterNumber"] or same_fn(h["companyRegisterNumber"], fn)]
        if not hits:
            # GISA found licenses, but none under this FN (e.g. one with a court suffix or a typo in its answer),
            # so this is never FALSE.
            return self.unknown(CHECK, NO_DETAILS_FOUND, queried_at)
        if len(hits) > MAX_DETAILS:
            # Too many to read within the budget, and a partial list could make hasRequiredLicenses wrong: the
            # licenses are listed from the search answer for a person to check, but the result stays UNKNOWN.
            details = {"matchedBy": "companyRegisterNumber", "licenses": [search_entry(h) for h in hits]}
            return self.unknown(CHECK, NO_DETAILS_FOUND, queried_at, details)
        licenses, answered_at = self._active_licenses(hits, key, deadline)
        details = {"matchedBy": "companyRegisterNumber", "licenses": licenses}
        return self.result(CHECK, TRUE if licenses else FALSE, answered_at or queried_at, details=details)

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
        if len(hits) > MAX_DETAILS:
            licenses = [search_entry(h) | holder(h) for h in hits]
            return self.unknown(CHECK, AMBIGUOUS_MATCH, queried_at, {"matchedBy": "name", "licenses": licenses})
        licenses, answered_at = self._active_licenses(hits, key, deadline, with_holder=True)
        queried_at = answered_at or queried_at
        if not licenses:
            return self.unknown(CHECK, NO_DETAILS_FOUND, queried_at)
        return self.unknown(CHECK, AMBIGUOUS_MATCH, queried_at, {"matchedBy": "name", "licenses": licenses})
