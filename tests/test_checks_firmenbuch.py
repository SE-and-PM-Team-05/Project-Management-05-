"""SCRUM-77, SCRUM-78: Firmenbuch adapter (REQ-FUNC-035). The Firmenbuch service is always mocked.

The made-up fixtures below follow the service's WSDL (fbw.wsdl): elements and attributes are in the operation's
namespace. Real answers recorded on 02.12.2026 (SCRUM-80) are in tests/fixtures/firmenbuch/; see the README
there for what was removed.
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
    utc_now,
)
from checks.runner import run_checks
from checks.sources.bmf import normalize_fn
from checks.sources.firmenbuch import (
    EXTRACT_NS,
    FIRMENBUCH_URL,
    MAX_EXTRACTS,
    SEARCH_NS,
    FirmenbuchAdapter,
    postcode_of,
)
from checks.sources.registry import validate

SOAP = "http://schemas.xmlsoap.org/soap/envelope/"
EXTRACT_RESPONSE_NS = "ns://firmenbuch.justiz.gv.at/Abfrage/v2/AuszugResponse"
SEARCH_RESPONSE_NS = "ns://firmenbuch.justiz.gv.at/Abfrage/SucheFirmaResponse"
TEST_KEY = "00000000-0000-0000-0000-000000000000"


@pytest.fixture(autouse=True)
def api_key(monkeypatch):
    monkeypatch.setenv("FIRMENBUCH_API_KEY", TEST_KEY)


def soap(body, status=200):
    xml = f'<?xml version="1.0" encoding="UTF-8"?><s:Envelope xmlns:s="{SOAP}"><s:Body>{body}</s:Body></s:Envelope>'
    return mock.Mock(status_code=status, content=xml.encode("utf-8"))


def extract(fn="123456a", name="Muster Bau GmbH", deleted=False, postcode="1010", town="Wien"):
    """An AUSZUG_V2_RESPONSE in the shape of the WSDL; a deleted company has its data marked as deleted."""
    gone = ' f:AUFRECHT="false" f:MIT_FIRMA_GELOESCHT_DURCH_VNR="7"' if deleted else ' f:AUFRECHT="true"'
    return soap(
        f"""<f:AUSZUG_V2_RESPONSE xmlns:f="{EXTRACT_RESPONSE_NS}" f:FNR="{fn}" f:STICHTAG="2026-11-28">
          <f:FIRMA>
            <f:FI_DKZ02 f:VNR="1" f:AUFRECHT="false"><f:BEZEICHNUNG>Muster Alt GmbH</f:BEZEICHNUNG></f:FI_DKZ02>
            <f:FI_DKZ02 f:VNR="3"{gone}><f:BEZEICHNUNG>{name}</f:BEZEICHNUNG></f:FI_DKZ02>
            <f:FI_DKZ03 f:VNR="1"{gone}>
              <f:STRASSE>Hauptstraße</f:STRASSE><f:HAUSNUMMER>1</f:HAUSNUMMER><f:PLZ>{postcode}</f:PLZ><f:ORT>{town}</f:ORT>
            </f:FI_DKZ03>
            <f:FI_DKZ07 f:VNR="1"{gone}>
              <f:RECHTSFORM><f:CODE>GES</f:CODE><f:TEXT>GmbH</f:TEXT></f:RECHTSFORM>
            </f:FI_DKZ07>
          </f:FIRMA>
          <f:VOLLZ><f:VNR>1</f:VNR><f:VOLLZUGSDATUM>2015-04-01</f:VOLLZUGSDATUM>
            <f:HG><f:CODE>001</f:CODE><f:TEXT>HG Wien</f:TEXT></f:HG><f:AZ>1 Fr 1/15</f:AZ>
            <f:ANTRAGSTEXT>Neueintragung</f:ANTRAGSTEXT></f:VOLLZ>
          <f:VOLLZ><f:VNR>7</f:VNR><f:VOLLZUGSDATUM>2025-03-31</f:VOLLZUGSDATUM>
            <f:HG><f:CODE>001</f:CODE><f:TEXT>HG Wien</f:TEXT></f:HG><f:AZ>1 Fr 7/25</f:AZ>
            <f:ANTRAGSTEXT>Löschung</f:ANTRAGSTEXT></f:VOLLZ>
        </f:AUSZUG_V2_RESPONSE>"""
    )


def search(*hits):
    """A SUCHEFIRMARESPONSE with (FN, name, seat) hits."""
    results = "".join(
        f"""<f:ERGEBNIS><f:FNR>{fn}</f:FNR><f:STATUS>aktuell</f:STATUS><f:NAME>{name}</f:NAME>
          <f:SITZ>{seat}</f:SITZ><f:RECHTSFORM><f:CODE>GES</f:CODE><f:TEXT>GmbH</f:TEXT></f:RECHTSFORM>
          <f:RECHTSEIGENSCHAFT></f:RECHTSEIGENSCHAFT><f:GERICHT><f:CODE>001</f:CODE><f:TEXT>HG Wien</f:TEXT></f:GERICHT>
        </f:ERGEBNIS>"""
        for fn, name, seat in hits
    )
    return soap(f'<f:SUCHEFIRMARESPONSE xmlns:f="{SEARCH_RESPONSE_NS}">{results}</f:SUCHEFIRMARESPONSE>')


NO_COMPANY = f'<f:AUSZUG_V2_RESPONSE xmlns:f="{EXTRACT_RESPONSE_NS}"/>'
FAULT = "<s:Fault><faultcode>s:Client</faultcode><faultstring>Fehler</faultstring></s:Fault>"


RECORDED = Path(__file__).parent / "fixtures" / "firmenbuch"


def recorded(name, status=200):
    """A real answer of the service, recorded on 02.12.2026 (SCRUM-80)."""
    return mock.Mock(status_code=status, content=(RECORDED / name).read_bytes())


def run(partner, *responses):
    with mock.patch("checks.sources.http.requests.post", side_effect=list(responses)) as post:
        [result] = FirmenbuchAdapter().run(partner, time.monotonic() + 8)
    return result, post


def request_fields(data):
    """A SOAP request body as (root element's name, {local name: text} of its fields)."""
    request = ET.fromstring(data)[0][0]
    return request.tag, {child.tag.rsplit("}", 1)[1]: child.text or "" for child in request}


def sent(post, call=0):
    """The SOAP request of one call, as {local name: text} of its fields, and the root element's name."""
    return request_fields(post.call_args_list[call].kwargs["data"])


def name_search(search_answer, extracts, delays=None):
    """A stand-in for requests.post for a name search: the search answer, then each extract by the FN asked for.

    A name search reads its extracts at the same time (SCRUM-109), so their order isn't fixed and the answers can't
    be given as a list in call order. `extracts` maps an FN to its answer, or to a list of answers (an exception is
    raised) used one per call, e.g. a timeout and then the extract for the retry. `delays` maps an FN to the
    seconds its answer takes.
    """
    queues = {fn: list(answer) if isinstance(answer, list) else [answer] for fn, answer in extracts.items()}
    delays = delays or {}
    lock = threading.Lock()

    def post(url, **kwargs):
        tag, fields = request_fields(kwargs["data"])
        if tag == f"{{{SEARCH_NS}}}SUCHEFIRMAREQUEST":
            return search_answer
        time.sleep(delays.get(fields["FNR"], 0))
        with lock:
            answer = queues[fields["FNR"]].pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    return post


def run_name_search(partner, search_answer, extracts, delays=None):
    post = name_search(search_answer, extracts, delays)
    with mock.patch("checks.sources.http.requests.post", side_effect=post) as mocked:
        [result] = FirmenbuchAdapter().run(partner, time.monotonic() + 8)
    return result, mocked


BY_FN = Partner(vat_number="ATU12345678", company_register_number="123456a")
BY_VIES_NAME = Partner(vat_number="ATU12345678", vies_name="MUSTER BAU GMBH", vies_address="Hauptstraße 1\n1010 Wien")


def test_req_func_035_fn_lookup_active_company_is_true_with_details():
    """REQ-FUNC-035: a lookup by FN of an active company → TRUE with FN, name, legal form and address."""
    result, post = run(BY_FN, extract())
    assert result.result == TRUE
    assert result.source == "Firmenbuch"
    assert result.details == {
        "companyRegisterNumber": "123456a",
        "registeredName": "Muster Bau GmbH",
        "legalForm": "GmbH",
        "registeredAddress": "Hauptstraße 1, 1010 Wien",
        "status": "active",
        "matchedBy": "companyRegisterNumber",
    }
    assert result.data_timestamp is not None
    tag, fields = sent(post)
    assert tag == f"{{{EXTRACT_NS}}}AUSZUG_V2_REQUEST"
    assert fields["FNR"] == "123456a"
    assert fields["UMFANG"] and fields["STICHTAG"]
    assert post.call_args.args[0] == FIRMENBUCH_URL
    assert post.call_args.kwargs["headers"]["X-API-KEY"] == TEST_KEY


def test_req_func_035_fn_is_normalized_before_the_lookup():
    """REQ-FUNC-035: "FN 123456 a" is looked up as "123456a"."""
    _, post = run(Partner(vat_number="ATU12345678", company_register_number="FN 123456 A"), extract())
    assert sent(post)[1]["FNR"] == "123456a"


def test_req_func_035_fn_lookup_deleted_company_is_false_with_deletion_date():
    """REQ-FUNC-035: a lookup by FN of a deleted company → FALSE with status "deleted" and the deletion date."""
    result, _ = run(BY_FN, extract(deleted=True))
    assert result.result == FALSE
    assert result.details["status"] == "deleted"
    assert result.details["deletedOn"] == "2025-03-31"
    assert result.details["registeredName"] == "Muster Bau GmbH"


def test_req_func_035_fn_not_in_register_is_false_without_details():
    """REQ-FUNC-035: an FN the register doesn't know → FALSE with empty details."""
    result, _ = run(BY_FN, soap(NO_COMPANY))
    assert result.result == FALSE
    assert result.details == {}


def test_req_func_035_vat_only_check_finds_the_company_by_the_vies_name():
    """REQ-FUNC-035: without an FN, one match for the VIES name → TRUE with its FN, matched by "viesName"."""
    result, post = run(BY_VIES_NAME, search(("123456a", "Muster Bau GmbH", "Wien")), extract())
    assert result.result == TRUE
    assert result.details["companyRegisterNumber"] == "123456a"
    assert result.details["matchedBy"] == "viesName"
    tag, fields = sent(post, 0)
    assert tag == f"{{{SEARCH_NS}}}SUCHEFIRMAREQUEST"
    assert fields["FIRMENWORTLAUT"] == "MUSTER BAU GMBH"
    assert list(fields) == [
        "FIRMENWORTLAUT", "EXAKTESUCHE", "SUCHBEREICH", "GERICHT", "RECHTSFORM", "RECHTSEIGENSCHAFT", "ORTNR"
    ]  # fmt: skip
    assert sent(post, 1)[1]["FNR"] == "123456a"


def test_req_func_035_given_name_is_used_when_vies_returned_none():
    """REQ-FUNC-035: without a VIES name the given company name is searched, matched by "name"."""
    partner = Partner(vat_number="ATU12345678", company_name="Muster Bau GmbH")
    result, post = run(partner, search(("123456a", "Muster Bau GmbH", "Wien")), extract())
    assert result.result == TRUE
    assert result.details["matchedBy"] == "name"
    assert sent(post, 0)[1]["FIRMENWORTLAUT"] == "Muster Bau GmbH"


TWO_HITS = (("123456a", "Muster Bau GmbH", "Wien"), ("654321b", "Muster-Bau G.m.b.H.", "Graz"))


def test_req_func_035_several_matches_are_narrowed_by_the_vies_postcode():
    """REQ-FUNC-035: several matches are narrowed by the postcode VIES returned, read from each extract."""
    graz = extract("654321b", "Muster-Bau G.m.b.H.", postcode="8010", town="Graz")
    result, post = run_name_search(BY_VIES_NAME, search(*TWO_HITS), {"123456a": extract(), "654321b": graz})
    assert result.result == TRUE
    assert result.details["companyRegisterNumber"] == "123456a"
    assert sorted(sent(post, n)[1]["FNR"] for n in (1, 2)) == ["123456a", "654321b"]


def test_req_func_035_postcode_is_ignored_if_no_match_has_it():
    """REQ-FUNC-035: if no match has the VIES postcode, all matches are kept (here: ambiguous)."""
    partner = Partner(vat_number="ATU12345678", vies_name="Muster Bau GmbH", vies_address="Ring 2\n5020 Salzburg")
    graz = extract("654321b", "Muster-Bau G.m.b.H.", postcode="8010", town="Graz")
    result, _ = run_name_search(partner, search(*TWO_HITS), {"123456a": extract(), "654321b": graz})
    assert (result.result, result.reason) == (UNKNOWN, AMBIGUOUS_MATCH)


def test_req_func_035_several_matches_left_are_ambiguous_with_candidates():
    """REQ-FUNC-035: several active matches left after the postcode → UNKNOWN / AMBIGUOUS_MATCH with candidates,
    in the order of the search even when a later extract is read first."""
    second = extract("654321b", "Muster-Bau G.m.b.H.")
    extracts = {"123456a": extract(), "654321b": second}
    result, _ = run_name_search(BY_VIES_NAME, search(*TWO_HITS), extracts, delays={"123456a": 0.3})
    assert (result.result, result.reason) == (UNKNOWN, AMBIGUOUS_MATCH)
    assert result.details == {
        "candidates": [
            {"companyRegisterNumber": "123456a", "registeredName": "Muster Bau GmbH", "legalForm": "GmbH"},
            {"companyRegisterNumber": "654321b", "registeredName": "Muster-Bau G.m.b.H.", "legalForm": "GmbH"},
        ]
    }


def test_req_func_035_deleted_matches_are_left_out():
    """REQ-FUNC-035: of two matches with the same postcode, the one active match → TRUE."""
    deleted = extract("654321b", "Muster-Bau G.m.b.H.", deleted=True)
    result, _ = run_name_search(BY_VIES_NAME, search(*TWO_HITS), {"123456a": extract(), "654321b": deleted})
    assert result.result == TRUE
    assert result.details["companyRegisterNumber"] == "123456a"


def test_req_int_013_too_many_matches_are_ambiguous_without_extracts():
    """REQ-INT-013, REQ-FUNC-035: more matches than MAX_EXTRACTS → AMBIGUOUS_MATCH at once, within the budget."""
    hits = [(f"{n}00000a", "Muster Bau GmbH", "Wien") for n in range(1, MAX_EXTRACTS + 2)]
    result, post = run(BY_VIES_NAME, search(*hits))
    assert (result.result, result.reason) == (UNKNOWN, AMBIGUOUS_MATCH)
    assert len(result.details["candidates"]) == MAX_EXTRACTS + 1
    assert post.call_count == 1


def test_req_func_035_name_search_without_match_is_never_false():
    """REQ-FUNC-035: a name search with no matching company → UNKNOWN / NO_DETAILS_FOUND, never FALSE."""
    for response in (search(), search(("999999z", "Muster Holz GmbH", "Wien"))):
        result, _ = run(BY_VIES_NAME, response)
        assert (result.result, result.reason) == (UNKNOWN, NO_DETAILS_FOUND)
        assert result.details == {}


def test_req_func_035_only_match_deleted_is_unknown_not_false():
    """REQ-FUNC-035: if the only match of a name search is deleted, the result is UNKNOWN, not FALSE."""
    result, _ = run(BY_VIES_NAME, search(("123456a", "Muster Bau GmbH", "Wien")), extract(deleted=True))
    assert (result.result, result.reason) == (UNKNOWN, NO_DETAILS_FOUND)


def test_req_func_035_given_address_does_not_narrow_matches():
    """REQ-FUNC-035: only the postcode VIES returned narrows matches, not the one of the given address."""
    partner = Partner(vat_number="ATU12345678", vies_name="Muster Bau GmbH", address="Hauptstraße 1, 1010 Wien")
    graz = extract("654321b", "Muster-Bau G.m.b.H.", postcode="8010", town="Graz")
    result, _ = run_name_search(partner, search(*TWO_HITS), {"123456a": extract(), "654321b": graz})
    assert (result.result, result.reason) == (UNKNOWN, AMBIGUOUS_MATCH)


def test_req_func_035_search_hit_without_a_company_in_its_extract_is_never_false():
    """REQ-FUNC-035: a hit whose extract holds no company is dropped → UNKNOWN / NO_DETAILS_FOUND, not FALSE."""
    result, _ = run(BY_VIES_NAME, search(("123456a", "Muster Bau GmbH", "Wien")), soap(NO_COMPANY))
    assert (result.result, result.reason) == (UNKNOWN, NO_DETAILS_FOUND)


def test_req_int_013_timeout_on_a_later_extract_is_source_unavailable():
    """REQ-INT-013: the 2nd extract timing out → SOURCE_UNAVAILABLE, not a result from half of the matches."""
    extracts = {"123456a": extract(), "654321b": [requests.Timeout(), requests.Timeout()]}
    result, _ = run_name_search(BY_VIES_NAME, search(*TWO_HITS), extracts)
    assert (result.result, result.reason, result.details) == (UNKNOWN, SOURCE_UNAVAILABLE, {"error": "TIMEOUT"})


FIVE_HITS = [(f"{n}00000a", "Muster Bau GmbH", "Wien") for n in range(1, MAX_EXTRACTS + 1)]


def test_req_int_013_five_extracts_of_2_s_each_are_read_within_the_budget():
    """REQ-INT-013, REQ-PERF-001, REQ-FUNC-035: five hits whose extracts take about 2 s each finish within the 8 s
    budget (SCRUM-109); read one after another they would take 10 s."""
    # Four deleted companies and one active one, so the answer is TRUE only if all five extracts were read.
    extracts = {fn: extract(fn, deleted=fn != "300000a") for fn, _, _ in FIVE_HITS}
    delays = dict.fromkeys(extracts, 2.0)
    started = time.monotonic()
    result, post = run_name_search(BY_VIES_NAME, search(*FIVE_HITS), extracts, delays)
    assert time.monotonic() - started < 4
    assert result.result == TRUE
    assert result.details["companyRegisterNumber"] == "300000a"
    assert post.call_count == 1 + MAX_EXTRACTS


def test_req_rel_003_each_extract_has_its_own_retry():
    """REQ-REL-003: an extract that times out is asked for again on its own, and the name search still gives TRUE."""
    deleted = extract("654321b", "Muster-Bau G.m.b.H.", deleted=True)
    extracts = {"123456a": extract(), "654321b": [requests.Timeout(), deleted]}
    result, post = run_name_search(BY_VIES_NAME, search(*TWO_HITS), extracts)
    assert result.result == TRUE
    assert result.details["companyRegisterNumber"] == "123456a"
    assert post.call_count == 1 + 2 + 1  # the search, both extracts, the one retry


def test_req_int_013_an_extract_still_running_at_the_deadline_is_source_unavailable():
    """REQ-INT-013, REQ-REL-003: if one extract isn't there by the deadline, the check ends then as UNKNOWN /
    SOURCE_UNAVAILABLE / TIMEOUT, and the extract that did arrive doesn't make it TRUE."""
    extracts = {"123456a": extract(), "654321b": extract("654321b", "Muster-Bau G.m.b.H.", deleted=True)}
    answer = name_search(search(*TWO_HITS), extracts)
    release = threading.Event()

    def post(url, **kwargs):
        if request_fields(kwargs["data"])[1].get("FNR") == "654321b":
            release.wait(5)  # this extract only arrives after the check has ended
        return answer(url, **kwargs)

    started = time.monotonic()
    try:
        with mock.patch("checks.sources.http.requests.post", side_effect=post):
            [result] = FirmenbuchAdapter().run(BY_VIES_NAME, time.monotonic() + 0.5)
        elapsed = time.monotonic() - started
    finally:
        # Let the late call end, so it can't log into a later test.
        release.set()
        for thread in threading.enumerate():
            if thread.name.startswith("firmenbuch"):
                thread.join(2)
    assert elapsed < 1.2
    assert (result.result, result.reason, result.details) == (UNKNOWN, SOURCE_UNAVAILABLE, {"error": "TIMEOUT"})


def test_req_int_013_soap_fault_with_http_500_is_not_retried(caplog):
    """REQ-INT-013: a SOAP 1.1 fault (HTTP 500) → SOURCE_UNAVAILABLE / SOAP_FAULT, logged, without a retry."""
    result, post = run(BY_FN, soap(FAULT, status=500))
    assert (result.result, result.reason, result.details) == (UNKNOWN, SOURCE_UNAVAILABLE, {"error": "SOAP_FAULT"})
    assert post.call_count == 1
    assert "Fehler" in caplog.text
    assert TEST_KEY not in caplog.text


def test_req_func_035_no_fn_and_no_name_is_unknown_without_a_call():
    """REQ-FUNC-035: no FN and no name to search by → UNKNOWN / NO_DETAILS_FOUND, the service isn't called."""
    result, post = run(Partner(vat_number="ATU12345678"))
    assert (result.result, result.reason) == (UNKNOWN, NO_DETAILS_FOUND)
    post.assert_not_called()


def test_req_func_038_non_austrian_partner_is_not_applicable():
    """REQ-FUNC-038: a partner with a non-Austrian VAT number and no FN → NOT_APPLICABLE, no call."""
    with mock.patch("checks.sources.http.requests.post") as post:
        [result] = run_checks(Partner(vat_number="DE123456789", vies_name="Muster GmbH"), [FirmenbuchAdapter()])
    assert result.result == NOT_APPLICABLE
    post.assert_not_called()
    assert FirmenbuchAdapter().applies_to(Partner(vat_number="DE123456789", company_register_number="123456a"))


def test_req_int_013_missing_api_key_is_source_unavailable(monkeypatch):
    """REQ-INT-013: without an API key the check is UNKNOWN / SOURCE_UNAVAILABLE and nothing is sent."""
    monkeypatch.delenv("FIRMENBUCH_API_KEY")
    result, post = run(BY_FN)
    assert (result.result, result.reason, result.details) == (UNKNOWN, SOURCE_UNAVAILABLE, {"error": "NOT_CONFIGURED"})
    post.assert_not_called()


def test_req_rel_003_one_retry_after_a_server_error():
    """REQ-REL-003: an HTTP 5xx is retried once within the budget."""
    result, post = run(BY_FN, mock.Mock(status_code=503, content=b""), extract())
    assert result.result == TRUE
    assert post.call_count == 2


@pytest.mark.parametrize(
    ("responses", "code"),
    [
        ([requests.Timeout(), requests.Timeout()], "TIMEOUT"),
        ([mock.Mock(status_code=401, content=b"")], "HTTP_401"),
        ([mock.Mock(status_code=200, content=b"not xml")], "INVALID_RESPONSE"),
        ([soap(FAULT, status=500)], "SOAP_FAULT"),
        ([soap("<FEHLER>Zugriff verweigert</FEHLER>")], "INVALID_RESPONSE"),
        ([search()], "INVALID_RESPONSE"),
    ],
)
def test_req_int_013_source_down_is_unknown_source_unavailable(responses, code, caplog):
    """REQ-INT-013: no usable answer → UNKNOWN / SOURCE_UNAVAILABLE with the reason; the key is never logged."""
    result, _ = run(BY_FN, *responses)
    assert (result.result, result.reason) == (UNKNOWN, SOURCE_UNAVAILABLE)
    assert result.details == {"error": code}
    assert TEST_KEY not in caplog.text


def test_req_func_035_recorded_active_company_by_fn_is_true():
    """REQ-FUNC-035: the real extract of an active company (STRABAG SE) → TRUE with FN, name, form and address."""
    partner = Partner(vat_number="ATU12345678", company_register_number="FN 088983 h")
    result, post = run(partner, recorded("extract_active_88983h.xml"))
    assert result.result == TRUE
    assert result.details == {
        "companyRegisterNumber": "88983h",
        "registeredName": "STRABAG SE",
        "legalForm": "Europäische Gesellschaft (SE)",
        "registeredAddress": "Triglavstraße 9, 9500 Villach",
        "status": "active",
        "matchedBy": "companyRegisterNumber",
    }
    assert sent(post)[1]["FNR"] == "88983h"


def test_req_func_035_recorded_deleted_company_by_fn_is_false():
    """REQ-FUNC-035: the real extract of a deleted company → FALSE with status "deleted" and the deletion date."""
    partner = Partner(vat_number="ATU12345678", company_register_number="250135x")
    result, _ = run(partner, recorded("extract_deleted_250135x.xml"))
    assert result.result == FALSE
    assert result.details == {
        "companyRegisterNumber": "250135x",
        "registeredName": "STRABAG Property and Facility Services GmbH",
        "status": "deleted",
        "deletedOn": "2015-09-24",
        "matchedBy": "companyRegisterNumber",
    }


@pytest.mark.parametrize("fault", ["fault_fn_not_found.xml", "fault_fn_invalid.xml"])
def test_req_func_035_recorded_fn_not_in_register_is_false(fault):
    """REQ-FUNC-035: the real fault for an FN that doesn't exist or can't exist (HTTP 500) → FALSE, no retry."""
    partner = Partner(vat_number="ATU12345678", company_register_number="999990z")
    result, post = run(partner, recorded(fault, status=500))
    assert (result.result, result.details) == (FALSE, {})
    assert post.call_count == 1


def test_req_func_035_recorded_search_finds_the_company_by_the_vies_name():
    """REQ-FUNC-035: the real search and extract for the VIES name "STRABAG SE" → TRUE with FN 88983h."""
    partner = Partner(vat_number="ATU12345678", vies_name="STRABAG SE")
    result, post = run(partner, recorded("search_strabag.xml"), recorded("extract_active_88983h.xml"))
    assert result.result == TRUE
    assert (result.details["companyRegisterNumber"], result.details["matchedBy"]) == ("88983h", "viesName")
    assert sent(post, 1)[1]["FNR"] == "88983h"


def test_req_func_035_search_hit_not_in_register_is_dropped_not_false():
    """REQ-FUNC-035: a name-search hit whose extract says the FN doesn't exist is left out, never FALSE."""
    hit = search(("123456a", "Muster Bau GmbH", "Wien"))
    result, _ = run(BY_VIES_NAME, hit, recorded("fault_fn_not_found.xml", status=500))
    assert (result.result, result.reason) == (UNKNOWN, NO_DETAILS_FOUND)


def test_req_func_035_fn_is_written_without_leading_zeros():
    """REQ-FUNC-035: the search writes "088983h", the extract "88983 h"; both are reported as "88983h"."""
    assert normalize_fn("088983h") == normalize_fn("FN 88983 h") == "88983h"


def test_req_maint_003_adapter_fits_the_registry():
    """REQ-MAINT-003: the adapter follows the common interface and can be registered."""
    assert validate([FirmenbuchAdapter()])[0].checks == ("inCompanyRegister",)


def test_req_func_035_postcode_of_an_austrian_address():
    """REQ-FUNC-035: the postcode used to narrow matches is the 4 digits before the town."""
    assert postcode_of("Hauptstraße 1\n1010 Wien") == "1010"
    assert postcode_of("Hauptstraße 1234, 8010 Graz") == "8010"
    assert postcode_of("") == ""


def test_req_func_039_vies_name_reaches_the_firmenbuch_and_its_fn_reaches_gisa():
    """REQ-FUNC-035, REQ-FUNC-039: a check with only a VAT number: VIES → Firmenbuch by the VIES name → GISA by the
    FN found (SCRUM-96), with the real recorded Firmenbuch answers."""
    from checks.sources.gisa import GISA_URL, GisaAdapter
    from checks.sources.vies import ViesAdapter

    gisa_requests = []

    def post(url, **kwargs):
        if url == FIRMENBUCH_URL:
            return firmenbuch_answers.pop(0)
        assert url == GISA_URL
        gisa_requests.append(kwargs["data"].decode("utf-8"))
        empty = "<GewerbeListe/>"
        body = f'<SearchPersonJurResponse xmlns="http://gisa.wien.gv.at/public_svc/V2"><SearchPersonJurResult>{empty}'
        return soap(body + "</SearchPersonJurResult></SearchPersonJurResponse>")

    firmenbuch_answers = [recorded("search_strabag.xml"), recorded("extract_active_88983h.xml")]
    vies = ({"valid": True, "name": "STRABAG SE", "address": "TRIGLAVSTRASSE 9\n9500 VILLACH"}, utc_now())
    with (
        mock.patch.dict("os.environ", {"GISA_API_KEY": "test-gisa-key"}),
        mock.patch("checks.sources.vies.query_vies", return_value=vies),
        mock.patch("checks.sources.http.requests.post", side_effect=post),
    ):
        results = run_checks(Partner(vat_number="ATU12345678"), [ViesAdapter(), FirmenbuchAdapter(), GisaAdapter()])
    by_check = {r.check: r for r in results}
    register = by_check["inCompanyRegister"]
    assert (register.result, register.details["matchedBy"]) == (TRUE, "viesName")
    assert register.details["companyRegisterNumber"] == "88983h"
    assert len(gisa_requests) == 1 and "<Firmenbuchnummer>88983h</Firmenbuchnummer>" in gisa_requests[0]
    assert by_check["inBusinessLicenseRegister"].result == FALSE


def test_req_func_039_firmenbuch_passes_on_an_fn_only_when_it_is_sure():
    """REQ-FUNC-039: only a TRUE result passes its FN on; an unclear name search passes nothing (SCRUM-96)."""
    adapter = FirmenbuchAdapter()
    found = adapter.result("inCompanyRegister", TRUE, utc_now(), details={"companyRegisterNumber": "88983h"})
    assert adapter.pass_on([found]) == {"firmenbuch_fn": "88983h"}
    assert adapter.pass_on([adapter.unknown("inCompanyRegister", AMBIGUOUS_MATCH)]) == {}
    assert adapter.pass_on([adapter.result("inCompanyRegister", FALSE, utc_now())]) == {}
