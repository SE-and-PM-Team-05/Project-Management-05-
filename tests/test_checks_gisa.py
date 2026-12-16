"""SCRUM-81, SCRUM-100: GISA adapter, every license of the partner with its status and responsible person
(REQ-FUNC-036), read in parallel within GISA's quota and the time budget (REQ-INT-013). GISA is always mocked.

The fixtures follow the service's XSDs (GisaPublicV2.svc?SingleWSDL) and the live answers recorded on 02.12.2026
(SCRUM-84, docs/sources/gisa.md); their values are made up, except in the tests named "live".
"""

import threading
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock

import pytest
import requests

from checks.results import (
    AMBIGUOUS_MATCH,
    FALSE,
    NO_DETAILS_FOUND,
    NOT_APPLICABLE,
    SOURCE_UNAVAILABLE,
    TRUE,
    UNKNOWN,
    Partner,
)
from checks.runner import run_checks
from checks.sources import gisa
from checks.sources.gisa import GISA_URL, SERVICE_NS, CallQuota, GisaAdapter
from checks.sources.registry import validate

SOAP = "http://schemas.xmlsoap.org/soap/envelope/"
TEST_KEY = "test-gisa-key"


@pytest.fixture(autouse=True)
def api_key(monkeypatch):
    monkeypatch.setenv("GISA_API_KEY", TEST_KEY)


@pytest.fixture(autouse=True)
def one_at_a_time(monkeypatch):
    """Licenses are read one after another unless a test says otherwise, so the mocked answers keep their order;
    and each test starts with GISA's quota unused."""
    monkeypatch.setattr(gisa, "PARALLEL_DETAILS", 1)
    monkeypatch.setattr(gisa, "DETAILS_QUOTA", CallQuota(100))


@pytest.fixture(autouse=True)
def today():
    with mock.patch("checks.sources.gisa.today_in_vienna", return_value="2026-12-01"):
        yield


def soap(body, status=200):
    xml = f'<?xml version="1.0" encoding="UTF-8"?><s:Envelope xmlns:s="{SOAP}"><s:Body>{body}</s:Body></s:Envelope>'
    return mock.Mock(status_code=status, content=xml.encode("utf-8"))


def answer(operation, content, returncode="OK", codes=()):
    meldungen = "".join(f"<Meldung><Code>{c}</Code><Beschreibung>Fehler</Beschreibung></Meldung>" for c in codes)
    return soap(
        f'<{operation}Response xmlns="{SERVICE_NS}"><{operation}Result xmlns="">'
        f"<Returncode>{returncode}</Returncode><MeldungListe>{meldungen}</MeldungListe>{content}"
        f"</{operation}Result></{operation}Response>"
    )


def search(*hits):
    """A SearchPersonJur answer with (GISA number, FN, holder name, license code, wording) hits."""
    entries = "".join(
        f"""<Gewerbe><GISAZahl>{number}</GISAZahl>
          <BerechtigungDaten><Berechtigung><GewerbeSchluessel>{code}</GewerbeSchluessel>
            <Wortlaut>{wording}</Wortlaut></Berechtigung></BerechtigungDaten>
          <InhaberDaten><Inhaber><JurPerson><Firmenname>{holder}</Firmenname><FBNummer>{fn}</FBNummer>
          </JurPerson></Inhaber></InhaberDaten>
          <StandortDaten><Standort><Postadresse><PLZ>1010</PLZ><Ort>Wien</Ort></Postadresse></Standort></StandortDaten>
        </Gewerbe>"""
        for number, fn, holder, code, wording in hits
    )
    return answer("SearchPersonJur", f"<GewerbeListe>{entries}</GewerbeListe>")


def details(
    number="12345678",
    code="1234",
    wording="Baumeister",
    since="2019-05-02T00:00:00",
    ended="",
    dormant=False,
    manager="Maria|Muster|Ing.|",
    manager_ended="",
    owner="",
    former_manager="",
):
    """A GetGewerbeV2 answer for one license; `manager` and `owner` are "first|family|title|post-title".

    `former_manager` is listed before the current one, with an appointment that ended in 2020.
    """

    def person(spec):
        first, family, title, after = spec.split("|")
        return (
            f"<NatPerson><Familienname>{family}</Familienname><Vorname>{first}</Vorname>"
            f"<Titel>{title}</Titel><NachTitel>{after}</NachTitel></NatPerson>"
        )

    end = f"<EndigungDatum>{ended}</EndigungDatum>" if ended else '<EndigungDatum xsi:nil="true"/>'
    holder = person(owner) if owner else "<JurPerson><Firmenname>Muster Bau GmbH</Firmenname></JurPerson>"
    managers = ""
    former = ""
    if former_manager:
        former = (
            f"<Geschaeftsfuehrer>{person(former_manager)}<RechtswirksamAb>2010-01-01T00:00:00</RechtswirksamAb>"
            "<EndigungDatum>2020-12-31T00:00:00</EndigungDatum></Geschaeftsfuehrer>"
        )
    if manager or former:
        manager_end = f"<EndigungDatum>{manager_ended}</EndigungDatum>" if manager_ended else ""
        managers = (
            f"<GeschaeftsfuehrerDaten>{former}<Geschaeftsfuehrer>{person(manager)}"
            f"<RechtswirksamAb>2019-05-02T00:00:00</RechtswirksamAb>{manager_end}"
            "</Geschaeftsfuehrer></GeschaeftsfuehrerDaten>"
            if manager
            else f"<GeschaeftsfuehrerDaten>{former}</GeschaeftsfuehrerDaten>"
        )
    return answer(
        "GetGewerbeV2",
        f"""<Gewerbe xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"><GISAZahl>{number}</GISAZahl>
          <BerechtigungDaten><Berechtigung><GewerbeSchluessel>{code}</GewerbeSchluessel>
            <Wortlaut>{wording}</Wortlaut><RechtswirksamAb>{since}</RechtswirksamAb>{end}
            <Ruhend><IstRuhend>{dormant if isinstance(dormant, str) else str(dormant).lower()}</IstRuhend></Ruhend>
          </Berechtigung></BerechtigungDaten>
          <InhaberDaten><Inhaber>{holder}</Inhaber></InhaberDaten>{managers}
        </Gewerbe>""",
    )


FAULT = "<s:Fault><faultcode>s:Client</faultcode><faultstring>Fehler</faultstring></s:Fault>"
HIT = ("12345678", "123456a", "Muster Bau GmbH", "1234", "Baumeister")
BY_FN = Partner(vat_number="ATU12345678", company_register_number="123456a")
BY_VIES_NAME = Partner(vat_number="ATU12345678", vies_name="MUSTER BAU GMBH")


def run(partner, *responses, budget=8):
    """The inBusinessLicenseRegister result of a synchronous check (8 s budget) and the mocked post."""
    with mock.patch("checks.sources.http.requests.post", side_effect=list(responses)) as post:
        [register] = GisaAdapter().run(partner, time.monotonic() + budget)
    assert register.check == "inBusinessLicenseRegister"
    return register, post


def sent(post, call=0):
    """The operation name and the fields inside `input` of one call, as {local name: text}."""
    operation = ET.fromstring(post.call_args_list[call].kwargs["data"])[0][0]
    return operation.tag.rsplit("}", 1)[1], {c.tag.rsplit("}", 1)[-1]: c.text or "" for c in operation[0]}


def test_req_func_036_fn_lookup_lists_active_licenses_with_responsible_person():
    """REQ-FUNC-036: a lookup by FN of a company with a license → TRUE plus the license and its manager."""
    result, post = run(BY_FN, search(HIT), details())
    assert result.result == TRUE
    assert result.source == "GISA"
    assert result.details == {
        "matchedBy": "companyRegisterNumber",
        "licenses": [
            {
                "gisaNumber": "12345678",
                "licenseCode": "1234",
                "name": "Baumeister",
                "status": "active",
                "responsiblePerson": "Ing. Maria Muster",
                "activeSince": "2019-05-02",
            }
        ],
    }
    assert result.data_timestamp is not None
    operation, fields = sent(post)
    assert operation == "SearchPersonJur"
    assert fields["Apikey"] == TEST_KEY
    assert fields["Firmenbuchnummer"] == "123456a"
    assert fields["SearchHistorisch"] == "false"
    assert sent(post, 1) == ("GetGewerbeV2", {"Apikey": TEST_KEY, "GISAZahl": "12345678"})
    assert post.call_args.args[0] == GISA_URL
    assert post.call_args.kwargs["headers"]["SOAPAction"] == f'"{SERVICE_NS}/IGisaPublic/GetGewerbeV2"'


def test_req_func_036_fn_is_normalized_before_the_search():
    """REQ-FUNC-036: "FN 123456 a" is searched as "123456a"."""
    _, post = run(Partner(vat_number="ATU12345678", company_register_number="FN 123456 A"), search(HIT), details())
    assert sent(post)[1]["Firmenbuchnummer"] == "123456a"


def test_req_func_036_ended_and_dormant_licenses_are_listed_with_their_status():
    """REQ-FUNC-036: every license is listed with its status (active, ended, dormant), in GISA's order."""
    hits = [
        HIT,
        ("22222222", "123456a", "Muster Bau GmbH", "5678", "Zimmermeister"),
        ("33333333", "123456a", "Muster Bau GmbH", "9012", "Erdbau"),
    ]
    result, _ = run(
        BY_FN,
        search(*hits),
        details(),
        details(number="22222222", ended="2024-06-30T00:00:00"),
        details(number="33333333", dormant=True),
    )
    assert result.result == TRUE
    licenses = result.details["licenses"]
    assert [(lic["gisaNumber"], lic["status"]) for lic in licenses] == [
        ("12345678", "active"),
        ("22222222", "ended"),
        ("33333333", "dormant"),
    ]
    assert licenses[1]["endedOn"] == "2024-06-30"
    assert "endedOn" not in licenses[0] and "endedOn" not in licenses[2]


def test_req_func_036_license_ending_later_is_still_active():
    """REQ-FUNC-036: a license with an end date after today is active until then."""
    result, _ = run(BY_FN, search(HIT), details(ended="2027-01-31T00:00:00"))
    assert result.result == TRUE
    assert result.details["licenses"][0]["status"] == "active"


def test_req_func_036_only_inactive_licenses_is_false():
    """REQ-FUNC-036: in GISA, but no license is active → FALSE, with the ended license listed."""
    result, _ = run(BY_FN, search(HIT), details(ended="2025-12-31T00:00:00"))
    assert result.result == FALSE
    assert result.details["matchedBy"] == "companyRegisterNumber"
    assert [(lic["gisaNumber"], lic["status"]) for lic in result.details["licenses"]] == [("12345678", "ended")]


def test_req_func_036_not_in_gisa_is_false_without_matched_by():
    """REQ-FUNC-036: an FN with no license in GISA → FALSE, `licenses` empty and no `matchedBy`."""
    result, post = run(BY_FN, search())
    assert result.result == FALSE
    assert result.details == {"licenses": []}
    assert post.call_count == 1


def test_req_func_036_hits_under_another_fn_are_unknown_not_false():
    """REQ-FUNC-036: GISA found licenses, but none under the FN as written here → UNKNOWN, never FALSE."""
    result, post = run(BY_FN, search(("99999999", "654321b", "Muster Bau GmbH", "1234", "Baumeister")))
    assert (result.result, result.reason) == (UNKNOWN, NO_DETAILS_FOUND)
    assert post.call_count == 1


@pytest.mark.parametrize("given", ["34160k", "034160k", "FN 34160 k"])
def test_req_func_036_fn_with_or_without_leading_zero_is_the_same(given):
    """REQ-FUNC-036: GISA writes the FN with a leading zero ("034160k", live answer); "34160k" is the same FN."""
    hit = ("10323908", "034160k", "PORR Bau GmbH", "503", "Brunnenmeister")
    result, _ = run(Partner(vat_number="ATU12345678", company_register_number=given), search(hit), details())
    assert result.result == TRUE
    assert result.details["matchedBy"] == "companyRegisterNumber"


def test_req_func_036_license_marked_dormant_with_1_is_dormant():
    """REQ-FUNC-036: IstRuhend is an xs:boolean, so "1" also means dormant."""
    result, _ = run(BY_FN, search(HIT), details(dormant="1"))
    assert result.result == FALSE
    assert result.details["licenses"][0]["status"] == "dormant"


def test_req_func_036_former_manager_is_not_responsible():
    """REQ-FUNC-036: a manager whose appointment ended is not named; a natural-person holder is named instead."""
    result, _ = run(BY_FN, search(HIT), details(manager_ended="2025-01-31T00:00:00", owner="Max|Muster||BSc"))
    assert result.details["licenses"][0]["responsiblePerson"] == "Max Muster, BSc"


def test_req_func_036_current_manager_listed_after_a_former_one_is_found():
    """REQ-FUNC-036: a former manager listed first doesn't hide the current one."""
    result, _ = run(BY_FN, search(HIT), details(former_manager="Otto|Alt||"))
    assert result.details["licenses"][0]["responsiblePerson"] == "Ing. Maria Muster"


def test_req_func_036_license_without_manager_and_legal_holder_has_no_responsible_person():
    """REQ-FUNC-036: no current manager and a company as holder → `responsiblePerson` is left out."""
    result, _ = run(BY_FN, search(HIT), details(manager=""))
    assert "responsiblePerson" not in result.details["licenses"][0]


def test_req_func_036_name_match_is_ambiguous_with_licenses():
    """REQ-FUNC-036: a match by name alone is never definite → UNKNOWN / AMBIGUOUS_MATCH with the licenses."""
    result, post = run(BY_VIES_NAME, search(HIT), details())
    assert (result.result, result.reason) == (UNKNOWN, AMBIGUOUS_MATCH)
    assert result.details["matchedBy"] == "name"
    assert result.details["licenses"][0]["responsiblePerson"] == "Ing. Maria Muster"
    assert result.details["licenses"][0]["companyRegisterNumber"] == "123456a"
    assert result.details["licenses"][0]["registeredName"] == "Muster Bau GmbH"
    assert sent(post)[1]["Name"] == "MUSTER BAU GMBH"


def test_req_func_036_name_matches_of_several_companies_name_each_holder():
    """REQ-FUNC-036: licenses found by name say which company holds each, so a person can tell them apart."""
    other = ("22222222", "654321b", "Muster Bau GmbH", "5678", "Zimmermeister")
    result, _ = run(BY_VIES_NAME, search(HIT, other), details(), details(number="22222222"))
    assert [(lic["gisaNumber"], lic["companyRegisterNumber"]) for lic in result.details["licenses"]] == [
        ("12345678", "123456a"),
        ("22222222", "654321b"),
    ]


def test_req_func_036_given_name_is_used_when_vies_returned_none():
    """REQ-FUNC-036: without an FN or a VIES name, GISA is searched by the given company name."""
    _, post = run(Partner(vat_number="ATU12345678", company_name="Muster Bau GmbH"), search(HIT), details())
    assert sent(post)[1]["Name"] == "Muster Bau GmbH"


def test_req_func_036_name_search_without_match_is_never_false():
    """REQ-FUNC-036: hits whose holder name doesn't match, or none, → UNKNOWN / NO_DETAILS_FOUND, never FALSE."""
    result, post = run(BY_VIES_NAME, search(("99999999", "654321b", "Muster Holz GmbH", "1234", "Tischler")))
    assert (result.result, result.reason) == (UNKNOWN, NO_DETAILS_FOUND)
    assert post.call_count == 1


def test_req_func_036_name_match_with_only_inactive_licenses_is_never_false():
    """REQ-FUNC-036: a name match whose licenses all ended → UNKNOWN / AMBIGUOUS_MATCH listing them, never FALSE."""
    result, _ = run(BY_VIES_NAME, search(HIT), details(ended="2025-12-31T00:00:00"))
    assert (result.result, result.reason) == (UNKNOWN, AMBIGUOUS_MATCH)
    assert result.details["licenses"][0]["status"] == "ended"


def test_req_func_036_no_fn_and_no_name_is_unknown_without_a_call():
    """REQ-FUNC-036: nothing to search GISA by → UNKNOWN / NO_DETAILS_FOUND, GISA is not called."""
    result, post = run(Partner(vat_number="ATU12345678"))
    assert (result.result, result.reason) == (UNKNOWN, NO_DETAILS_FOUND)
    assert post.call_count == 0


def test_req_func_038_non_austrian_partner_is_not_applicable():
    """REQ-FUNC-038: GISA is Austrian, so a foreign partner without an FN gets NOT_APPLICABLE."""
    with mock.patch("checks.sources.http.requests.post") as post:
        results = run_checks(Partner(vat_number="DE123456789", company_name="Muster GmbH"), [GisaAdapter()])
    assert [r.result for r in results] == [NOT_APPLICABLE]
    assert post.call_count == 0


def test_req_int_013_missing_api_key_is_source_unavailable(monkeypatch):
    """REQ-INT-013: without GISA_API_KEY the check is UNKNOWN / SOURCE_UNAVAILABLE, GISA is not called."""
    monkeypatch.delenv("GISA_API_KEY")
    result, post = run(BY_FN)
    assert (result.result, result.reason, result.details) == (UNKNOWN, SOURCE_UNAVAILABLE, {"error": "NOT_CONFIGURED"})
    assert post.call_count == 0


def test_req_int_013_rejected_api_key_is_source_unavailable():
    """REQ-INT-013: Meldung 300 (key unknown or expired) → UNKNOWN / SOURCE_UNAVAILABLE, never FALSE."""
    result, _ = run(BY_FN, answer("SearchPersonJur", "", returncode="ERROR", codes=["300"]))
    assert (result.result, result.reason, result.details) == (UNKNOWN, SOURCE_UNAVAILABLE, {"error": "INVALID_API_KEY"})


def test_req_int_013_other_gisa_error_is_source_unavailable():
    """REQ-INT-013: any other Returncode ERROR → UNKNOWN / SOURCE_UNAVAILABLE, so it can't look like "no licenses"."""
    result, _ = run(BY_FN, search(HIT), answer("GetGewerbeV2", "", returncode="ERROR", codes=["1000"]))
    assert (result.result, result.reason, result.details) == (UNKNOWN, SOURCE_UNAVAILABLE, {"error": "GISA_ERROR"})


def test_req_int_013_gisa_error_on_a_name_search_is_source_unavailable():
    """REQ-INT-013: Returncode ERROR on a name search → UNKNOWN / SOURCE_UNAVAILABLE, not NO_DETAILS_FOUND."""
    result, _ = run(BY_VIES_NAME, answer("SearchPersonJur", "", returncode="ERROR", codes=["1050"]))
    assert (result.result, result.reason, result.details) == (UNKNOWN, SOURCE_UNAVAILABLE, {"error": "GISA_ERROR"})


def test_req_int_013_soap_fault_on_a_name_search_is_source_unavailable():
    """REQ-INT-013: a SOAP fault on a name search → UNKNOWN / SOURCE_UNAVAILABLE, not retried."""
    result, post = run(BY_VIES_NAME, soap(FAULT, status=500))
    assert (result.result, result.reason, result.details) == (UNKNOWN, SOURCE_UNAVAILABLE, {"error": "SOAP_FAULT"})
    assert post.call_count == 1


def test_req_int_013_soap_fault_with_http_500_is_not_retried():
    """REQ-INT-013: a SOAP fault is GISA rejecting the request, so it is not asked again."""
    result, post = run(BY_FN, soap(FAULT, status=500))
    assert result.details == {"error": "SOAP_FAULT"}
    assert post.call_count == 1


def test_req_rel_003_one_retry_after_a_server_error():
    """REQ-REL-003: an HTTP 5xx is retried once within the budget."""
    result, post = run(BY_FN, mock.Mock(status_code=503, content=b""), search(HIT), details())
    assert result.result == TRUE
    assert post.call_count == 3


@pytest.mark.parametrize(
    ("responses", "code"),
    [
        ([requests.Timeout(), requests.Timeout()], "TIMEOUT"),
        ([requests.ConnectionError(), requests.ConnectionError()], "NETWORK_ERROR"),
        ([mock.Mock(status_code=400, content=b"")], "HTTP_400"),
        ([soap("<Other/>")], "INVALID_RESPONSE"),
        ([mock.Mock(status_code=200, content=b"<html>Wartung</html")], "INVALID_RESPONSE"),
        ([mock.Mock(status_code=200, content=b"Service temporarily unavailable")], "INVALID_RESPONSE"),
    ],
)
def test_req_int_013_source_down_is_unknown_source_unavailable(responses, code):
    """REQ-INT-013: no usable answer from GISA → UNKNOWN / SOURCE_UNAVAILABLE with a short error code."""
    result, _ = run(BY_FN, *responses)
    assert (result.result, result.reason, result.details) == (UNKNOWN, SOURCE_UNAVAILABLE, {"error": code})


def test_req_int_013_timeout_on_a_later_license_is_source_unavailable():
    """REQ-INT-013: if GISA stops answering while licenses are read, the check is unavailable, not FALSE."""
    two = [HIT, ("22222222", "123456a", "Muster Bau GmbH", "5678", "Zimmermeister")]
    result, _ = run(BY_FN, search(*two), details(), requests.Timeout(), requests.Timeout())
    assert (result.result, result.reason) == (UNKNOWN, SOURCE_UNAVAILABLE)


def test_req_maint_003_adapter_fits_the_registry():
    """REQ-MAINT-003, REQ-FUNC-037: the GISA adapter passes the registry checks, without hasRequiredLicenses."""
    assert validate([GisaAdapter()])[0].checks == ("inBusinessLicenseRegister",)


# --- Live answers recorded with poc/poc_gisa.py (SCRUM-84) ---

# SearchPersonJur for FN 88983h on 02.12.2026, as GISA sent it: no hits, and no Returncode at all.
LIVE_SEARCH_WITHOUT_HITS = (
    '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/"><s:Body>'
    '<SearchPersonJurResponse xmlns="http://gisa.wien.gv.at/public_svc/V2">'
    '<SearchPersonJurResult xmlns:i="http://www.w3.org/2001/XMLSchema-instance"><GewerbeListe xmlns=""/>'
    "</SearchPersonJurResult></SearchPersonJurResponse></s:Body></s:Envelope>"
)


def test_req_func_036_live_answer_without_hits_and_without_returncode_is_false():
    """REQ-FUNC-036: GISA's real answer to an FN it has no licenses for → FALSE, not GISA_ERROR."""
    result, post = run(BY_FN, mock.Mock(status_code=200, content=LIVE_SEARCH_WITHOUT_HITS.encode()))
    assert result.result == FALSE
    assert result.details == {"licenses": []}
    assert post.call_count == 1


@pytest.mark.parametrize(("code", "error"), [("1050", "GISA_ERROR"), ("300", "INVALID_API_KEY")])
def test_req_int_013_meldung_without_returncode_is_unavailable_not_false(code, error):
    """REQ-INT-013: an error Meldung without a Returncode → UNKNOWN / SOURCE_UNAVAILABLE, never FALSE."""
    answer_with_meldung = LIVE_SEARCH_WITHOUT_HITS.replace(
        "<GewerbeListe", f"<MeldungListe><Meldung><Code>{code}</Code></Meldung></MeldungListe><GewerbeListe"
    )
    result, _ = run(BY_FN, mock.Mock(status_code=200, content=answer_with_meldung.encode()))
    assert (result.result, result.reason, result.details) == (UNKNOWN, SOURCE_UNAVAILABLE, {"error": error})


def test_req_func_036_searches_by_the_fn_the_firmenbuch_found():
    """REQ-FUNC-036, REQ-FUNC-039: without a given FN, GISA searches by the FN the Firmenbuch found (SCRUM-96)."""
    partner = Partner(vat_number="ATU12345678", vies_name="MUSTER BAU GMBH", firmenbuch_fn="123456a")
    result, post = run(partner, search(HIT), details())
    assert (result.result, result.details["matchedBy"]) == (TRUE, "companyRegisterNumber")
    assert sent(post)[1]["Firmenbuchnummer"] == "123456a"
    assert "Name" not in sent(post)[1]


# --- Large builders: every license, read in parallel within the quota and the budget (SCRUM-100) ---

MANY = Path(__file__).parent / "fixtures" / "gisa" / "many_licenses"
BIG_BUILDER = Partner(vat_number="ATU12345678", company_register_number="12345a")


class GisaFromFiles:
    """Answers each GISA call from the files of one lookup by its GISA number (tests/fixtures/gisa/README.md), in
    any order and from several threads; counts how many calls run at the same time."""

    def __init__(self, folder, delay=0.0):
        self.folder, self.delay = folder, delay
        self.lock = threading.Lock()
        self.running = self.most_at_once = self.details_calls = 0

    def __call__(self, url, data, **kwargs):
        operation, fields = sent(mock.Mock(call_args_list=[mock.Mock(kwargs={"data": data})]))
        if operation == "SearchPersonJur":
            name = "search.xml"
        else:
            name = f"details_{fields['GISAZahl']}.xml"
            with self.lock:
                self.details_calls += 1
                self.running += 1
                self.most_at_once = max(self.most_at_once, self.running)
            time.sleep(self.delay)
            with self.lock:
                self.running -= 1
        return mock.Mock(status_code=200, content=(self.folder / name).read_bytes())


def run_from_files(partner, gisa_files, budget):
    with mock.patch("checks.sources.http.requests.post", side_effect=gisa_files):
        started = time.monotonic()
        [result] = GisaAdapter().run(partner, started + budget)
    return result, time.monotonic() - started


def test_req_func_036_large_builder_lists_every_license(monkeypatch):
    """REQ-FUNC-036: a company with 55 licenses → TRUE plus all 55 with status, in GISA's order (SCRUM-100)."""
    monkeypatch.setattr(gisa, "PARALLEL_DETAILS", 5)
    gisa_files = GisaFromFiles(MANY, delay=0.02)
    result, _ = run_from_files(BIG_BUILDER, gisa_files, budget=100)
    assert result.result == TRUE
    licenses = result.details["licenses"]
    assert [lic["gisaNumber"] for lic in licenses] == [str(20000000 + i) for i in range(55)]
    statuses = [lic["status"] for lic in licenses]
    assert (statuses.count("active"), statuses.count("ended"), statuses.count("dormant")) == (50, 3, 2)
    assert all(lic["responsiblePerson"].startswith("Ing. Maria Muster") for lic in licenses)
    assert gisa_files.details_calls == 55


def test_req_func_036_licenses_are_read_five_at_a_time(monkeypatch):
    """REQ-FUNC-036: licenses are read in parallel, at most PARALLEL_DETAILS (5) at the same time."""
    monkeypatch.setattr(gisa, "PARALLEL_DETAILS", 5)
    gisa_files = GisaFromFiles(MANY, delay=0.05)
    result, took = run_from_files(BIG_BUILDER, gisa_files, budget=100)
    assert result.result == TRUE
    assert gisa_files.most_at_once == 5
    # 55 calls of 0.05 s one by one would take 2.75 s; 5 at a time about 0.55 s.
    assert took < 2


def test_req_int_013_licenses_that_dont_fit_the_budget_are_unknown_not_partial(monkeypatch):
    """REQ-INT-013, REQ-FUNC-036: a synchronous check whose licenses can't all be read within the budget →
    UNKNOWN / NO_DETAILS_FOUND listed from the search answer, never a TRUE from a partial list, and in time."""
    monkeypatch.setattr(gisa, "PARALLEL_DETAILS", 5)
    result, took = run_from_files(BIG_BUILDER, GisaFromFiles(MANY, delay=0.2), budget=1)
    assert (result.result, result.reason) == (UNKNOWN, NO_DETAILS_FOUND)
    assert result.details["matchedBy"] == "companyRegisterNumber"
    assert len(result.details["licenses"]) == 55
    first = {"gisaNumber": "20000000", "licenseCode": "500", "name": "Baumeister (Standort 1)"}
    assert result.details["licenses"][0] == first
    assert took < 1


def test_req_int_013_name_matches_that_dont_fit_the_budget_are_listed_from_the_search():
    """REQ-INT-013, REQ-FUNC-036: by name, licenses that can't all be read in time are listed from the search
    answer with their holder, still UNKNOWN / AMBIGUOUS_MATCH."""
    hits = [(str(10000000 + i), "", "Muster Bau GmbH", "1234", "Baumeister") for i in range(3)]

    def post(url, data, **kwargs):
        if b"SearchPersonJur" in data:
            return search(*hits)
        time.sleep(1)
        return details()

    with mock.patch("checks.sources.http.requests.post", side_effect=post):
        [result] = GisaAdapter().run(BY_VIES_NAME, time.monotonic() + 0.6)
    assert (result.result, result.reason) == (UNKNOWN, AMBIGUOUS_MATCH)
    assert result.details["licenses"][0] == {
        "gisaNumber": "10000000",
        "licenseCode": "1234",
        "name": "Baumeister",
        "registeredName": "Muster Bau GmbH",
    }


def test_req_int_013_quota_of_details_calls_is_kept(monkeypatch):
    """REQ-INT-013: no more GetGewerbeV2 calls than GISA's quota allows; licenses beyond it within the budget →
    UNKNOWN, not a partial TRUE (SCRUM-100)."""
    monkeypatch.setattr(gisa, "PARALLEL_DETAILS", 5)
    monkeypatch.setattr(gisa, "DETAILS_QUOTA", CallQuota(10))
    gisa_files = GisaFromFiles(MANY)
    result, _ = run_from_files(BIG_BUILDER, gisa_files, budget=1)
    assert (result.result, result.reason) == (UNKNOWN, NO_DETAILS_FOUND)
    assert gisa_files.details_calls == 10


def test_req_int_013_call_quota_waits_for_a_free_call(monkeypatch):
    """REQ-INT-013: the quota allows `per_minute` calls in any 60 s; the next one waits until the oldest is a
    minute old, or gives up when that is after the deadline."""
    clock = [1000.0]
    monkeypatch.setattr(gisa.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(gisa.time, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds))
    quota = CallQuota(2)
    assert quota.take(deadline=1100) and quota.take(deadline=1100)
    assert not quota.take(deadline=1030)  # the next free call is at 1060
    assert quota.take(deadline=1100)
    assert clock[0] == 1060


def test_req_int_013_each_call_has_its_own_limit_without_a_budget():
    """REQ-INT-013: without a budget (web form), one GISA call still gets at most CALL_BUDGET, retry included."""
    with mock.patch("checks.sources.http.requests.post", side_effect=[requests.Timeout(), requests.Timeout()]) as post:
        [result] = GisaAdapter().run(BY_FN, time.monotonic() + 100)
    assert (result.result, result.reason, result.details) == (UNKNOWN, SOURCE_UNAVAILABLE, {"error": "TIMEOUT"})
    assert post.call_args_list[0].kwargs["timeout"] <= gisa.CALL_BUDGET


# --- Review of #85: fail fast when GISA hangs, and keep the quota with retries and several processes ---


def test_req_int_013_hanging_gisa_ends_a_web_check_after_the_first_failed_license(monkeypatch):
    """REQ-INT-013, REQ-REL-003: if GISA hangs on the license details, a web check (no budget) gives up after the
    first license that fails, not after all 55 have run into their own time limit (review of #85)."""
    monkeypatch.setattr(gisa, "PARALLEL_DETAILS", 5)
    monkeypatch.setattr(gisa, "CALL_BUDGET", 0.3)
    search_answer = (MANY / "search.xml").read_bytes()
    details_calls = []

    def post(url, data, timeout, **kwargs):
        if b"SearchPersonJur" in data:
            return mock.Mock(status_code=200, content=search_answer)
        details_calls.append(timeout)
        time.sleep(timeout)
        raise requests.Timeout()

    with mock.patch("checks.sources.http.requests.post", side_effect=post):
        started = time.monotonic()
        [result] = GisaAdapter().run(BIG_BUILDER, started + 100)
        took = time.monotonic() - started
    assert (result.result, result.reason, result.details) == (UNKNOWN, SOURCE_UNAVAILABLE, {"error": "TIMEOUT"})
    # One round of 5 calls (with their retries) takes about 0.3 s; all 11 rounds would take about 3.3 s.
    assert took < 1.5
    assert len(details_calls) < 20


def test_req_int_013_a_retry_counts_against_the_quota(monkeypatch):
    """REQ-INT-013: GISA counts every call, so a retried license uses two calls of the quota."""
    monkeypatch.setattr(gisa, "DETAILS_QUOTA", CallQuota(10))
    result, post = run(BY_FN, search(HIT), mock.Mock(status_code=503, content=b""), details())
    assert result.result == TRUE
    assert len(gisa.DETAILS_QUOTA.calls) == 2


def test_req_int_013_no_retry_without_a_free_call_of_the_quota(monkeypatch):
    """REQ-INT-013: when the quota has no call left for the retry, there is no retry (never above the quota)."""
    monkeypatch.setattr(gisa, "DETAILS_QUOTA", CallQuota(1))
    result, post = run(BY_FN, search(HIT), mock.Mock(status_code=503, content=b""), details())
    assert post.call_count == 2  # the search and one detail call, no retry
    assert (result.result, result.reason) == (UNKNOWN, SOURCE_UNAVAILABLE)


@pytest.mark.parametrize(
    ("environ", "per_minute"),
    [
        ({}, 100),  # gunicorn.conf.py's default of 2 processes
        ({"WEB_CONCURRENCY": "4"}, 50),
        ({"WEB_CONCURRENCY": "1"}, 200),
        ({"WEB_CONCURRENCY": "4", "GISA_DETAILS_PER_MINUTE": "25"}, 25),  # e.g. 2 instances × 4 processes
    ],
)
def test_req_int_013_quota_is_shared_between_the_processes(environ, per_minute):
    """REQ-INT-013: by default each gunicorn process gets 200 / WEB_CONCURRENCY calls per minute, so all of them
    together stay within GISA's 200; GISA_DETAILS_PER_MINUTE overrides it (several instances)."""
    assert gisa.details_per_minute(environ) == per_minute
