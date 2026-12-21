"""SCRUM-39: person-based risk findings (REQ-FUNC-080, REQ-FUNC-082). No test calls a real register.

The FUN/PER entries of the made-up Firmenbuch extracts follow the service's WSDL as far as it is known: the
recorded STRABAG extract had its board members removed (tests/fixtures/firmenbuch/README.md).
"""

import time
import xml.etree.ElementTree as ET
from datetime import UTC, date, datetime
from unittest import mock

import pytest
from django.urls import reverse
from django.utils import timezone

from checks.findings import FINDING, person_findings
from checks.models import CheckRequest, FakeCompany, ListedCompanyPerson, SyncLog
from checks.people import normalize_person_name
from checks.results import AMBIGUOUS_MATCH, TRUE, UNKNOWN, CheckResult, Partner, Person, all_checks_passed
from checks.sources import bmf_feed, gisa
from checks.sources.firmenbuch import EXTRACT_NS, FirmenbuchAdapter, parse_people, read_people
from checks.sources.gisa import HOLDER_ROLE, MANAGER_ROLE, CallQuota, GisaAdapter
from checks.sources.http import SourceUnavailable
from checks.sync import sync_listed_people
from tests import test_checks_gisa as gisa_answers
from tests.bmf_samples import COMPANY, PERSON, feed, item
from tests.test_checks_api import hfu, make_user, post, vies  # noqa: F401 – the sources stay mocked

EXTRACT_RESPONSE_NS = "ns://firmenbuch.justiz.gv.at/Abfrage/v2/AuszugResponse"
SOAP = "http://schemas.xmlsoap.org/soap/envelope/"
SYNCED = datetime(2026, 12, 20, 3, 20, tzinfo=UTC)
MANAGER = "Geschäftsführer/in"


def extract_with_people(fn="123456a", name="Muster Bau GmbH"):
    """An AUSZUG_V2_RESPONSE of an active company with four functions: a current manager (PNR A), a current
    shareholder (B), a former manager (C, AUFRECHT false) and a GmbH as shareholder (D, a legal person)."""
    body = f"""<f:AUSZUG_V2_RESPONSE xmlns:f="{EXTRACT_RESPONSE_NS}" f:FNR="{fn}" f:STICHTAG="2026-12-21">
      <f:FIRMA>
        <f:FI_DKZ02 f:VNR="1" f:AUFRECHT="true"><f:BEZEICHNUNG>{name}</f:BEZEICHNUNG></f:FI_DKZ02>
        <f:FI_DKZ03 f:VNR="1" f:AUFRECHT="true"><f:STRASSE>Hauptstraße</f:STRASSE><f:HAUSNUMMER>1</f:HAUSNUMMER>
          <f:PLZ>1010</f:PLZ><f:ORT>Wien</f:ORT></f:FI_DKZ03>
        <f:FI_DKZ07 f:VNR="1" f:AUFRECHT="true"><f:RECHTSFORM><f:CODE>GES</f:CODE><f:TEXT>GmbH</f:TEXT>
          </f:RECHTSFORM></f:FI_DKZ07>
      </f:FIRMA>
      <f:FUN f:PNR="A" f:FKEN="GF" f:FKENTEXT="{MANAGER}" f:AUFRECHT="true"/>
      <f:FUN f:PNR="B" f:FKEN="GES" f:FKENTEXT="Gesellschafter/in" f:AUFRECHT="true"/>
      <f:FUN f:PNR="C" f:FKEN="GF" f:FKENTEXT="{MANAGER}" f:AUFRECHT="false"/>
      <f:FUN f:PNR="D" f:FKEN="GES" f:FKENTEXT="Gesellschafter/in" f:AUFRECHT="true"/>
      <f:PER f:PNR="A"><f:PE_DKZ02 f:AUFRECHT="true"><f:TITELVOR>Ing.</f:TITELVOR><f:VORNAME>Max</f:VORNAME>
        <f:NACHNAME>Schein</f:NACHNAME><f:GEBURTSDATUM>1970-01-01</f:GEBURTSDATUM></f:PE_DKZ02></f:PER>
      <f:PER f:PNR="B"><f:PE_DKZ02 f:AUFRECHT="true"><f:NAME_FORMATIERT>Eva Muster</f:NAME_FORMATIERT>
        <f:VORNAME>Eva</f:VORNAME><f:NACHNAME>Muster</f:NACHNAME></f:PE_DKZ02></f:PER>
      <f:PER f:PNR="C"><f:PE_DKZ02 f:AUFRECHT="true"><f:VORNAME>Otto</f:VORNAME><f:NACHNAME>Alt</f:NACHNAME>
        </f:PE_DKZ02></f:PER>
      <f:PER f:PNR="D"><f:PE_DKZ02 f:AUFRECHT="true"><f:BEZEICHNUNG>Holding GmbH</f:BEZEICHNUNG></f:PE_DKZ02></f:PER>
    </f:AUSZUG_V2_RESPONSE>"""
    xml = f'<?xml version="1.0" encoding="UTF-8"?><s:Envelope xmlns:s="{SOAP}"><s:Body>{body}</s:Body></s:Envelope>'
    return mock.Mock(status_code=200, content=xml.encode("utf-8"))


def body_of(response):
    return ET.fromstring(response.content)[0][0]


@pytest.fixture
def keys(monkeypatch):
    monkeypatch.setenv("FIRMENBUCH_API_KEY", "test-key")
    monkeypatch.setenv("GISA_API_KEY", "test-key")
    monkeypatch.setattr(gisa, "PARALLEL_DETAILS", 1)
    monkeypatch.setattr(gisa, "DETAILS_QUOTA", CallQuota(100))


# --- Names ---


def test_req_func_080_person_names_match_regardless_of_titles_case_and_order():
    """REQ-FUNC-080: "Ing. Max SCHEIN, BSc", "Schein Max" and "Dipl.-Ing. Max Schein" are the same name."""
    assert normalize_person_name("Ing. Max SCHEIN, BSc") == "max schein"
    assert normalize_person_name("Schein Max") == "max schein"
    assert normalize_person_name("Dipl.-Ing. Max Schein") == "max schein"
    assert normalize_person_name("Dr. Maria Muster-Huber") == "huber maria muster"


def test_req_func_080_a_single_word_never_matches():
    """REQ-FUNC-080: a name with one word left after the titles can't link two people."""
    assert normalize_person_name("Mag. Schein") == ""
    assert normalize_person_name("") == ""


# --- Firmenbuch: the people of an extract ---


def test_req_func_080_extract_gives_the_current_functions_of_natural_persons():
    """REQ-FUNC-080: current manager and shareholder are read; a former function and a GmbH as shareholder aren't."""
    people = parse_people(body_of(extract_with_people()))
    assert people == [Person("Max Schein", MANAGER), Person("Eva Muster", "Gesellschafter/in")]


def test_req_func_080_firmenbuch_result_carries_the_people_but_never_stores_them(keys):
    """REQ-FUNC-080, REQ-COMP-001: the people reach the findings, but not the details or the response."""
    partner = Partner(vat_number="ATU12345678", company_register_number="123456a")
    with mock.patch("checks.sources.http.requests.post", return_value=extract_with_people()):
        [result] = FirmenbuchAdapter().run(partner, time.monotonic() + 8)
    assert result.result == TRUE
    assert Person("Max Schein", MANAGER) in result.people
    assert "people" not in str(result.to_json()) and "Schein" not in str(result.to_json())
    assert "1970" not in str(result)


def test_req_func_080_read_people_of_a_listed_company(keys):
    """REQ-FUNC-080: the sync reads the people of one FN; an FN the register doesn't know has none (None)."""
    with mock.patch("checks.sources.http.requests.post", return_value=extract_with_people()) as sent:
        assert read_people("123456a", "test-key", time.monotonic() + 8)[0] == Person("Max Schein", MANAGER)
    assert EXTRACT_NS.encode() in sent.call_args.kwargs["data"]
    fault = (
        f'<?xml version="1.0"?><s:Envelope xmlns:s="{SOAP}"><s:Body><s:Fault><faultcode>s:Server</faultcode>'
        "<faultstring>Firmenbuchnummer existiert nicht</faultstring></s:Fault></s:Body></s:Envelope>"
    )
    with mock.patch(
        "checks.sources.http.requests.post", return_value=mock.Mock(status_code=500, content=fault.encode())
    ):
        assert read_people("999990z", "test-key", time.monotonic() + 8) is None


# --- GISA: the responsible people ---


def test_req_func_080_gisa_by_fn_gives_the_responsible_people(keys):
    """REQ-FUNC-080: the license's manager, or the holder who exercises it, with GISA's role; details unchanged."""
    with mock.patch("checks.sources.gisa.today_in_vienna", return_value="2026-12-01"):
        result, _ = gisa_answers.run(
            gisa_answers.BY_FN,
            gisa_answers.search(gisa_answers.HIT, ("12345679", "123456a", "Muster Bau GmbH", "5678", "Maler")),
            gisa_answers.details(),
            gisa_answers.details(number="12345679", manager="", owner="Max|Schein||"),
        )
    assert result.people == (Person("Ing. Maria Muster", MANAGER_ROLE), Person("Max Schein", HOLDER_ROLE))
    assert all("_responsible" not in entry for entry in result.details["licenses"])


def test_req_func_080_gisa_by_name_gives_no_people(keys):
    """REQ-FUNC-080: licenses found by name may belong to another company, so their people never reach a finding."""
    partner = Partner(vat_number="ATU12345678", vies_name="MUSTER BAU GMBH")
    with mock.patch("checks.sources.gisa.today_in_vienna", return_value="2026-12-01"):
        result, _ = gisa_answers.run(partner, gisa_answers.search(gisa_answers.HIT), gisa_answers.details())
    assert result.reason == AMBIGUOUS_MATCH
    assert result.people == ()
    assert "_responsible" not in str(result.details)


# --- BMF list: listed persons ---


@pytest.mark.django_db
def test_req_func_080_bmf_import_marks_listed_persons():
    """REQ-FUNC-080: an entry with a date of birth is a listed person; the date itself is never stored."""
    parsed = bmf_feed.parse(feed(item("Schein Bau GmbH", COMPANY), item("Max Schein", PERSON)))
    assert [(e.name, e.is_person) for e in parsed.entries] == [("Schein Bau GmbH", False), ("Max Schein", True)]
    assert "1980" not in str(parsed.entries)


# --- The sync of the listed companies' people ---


def listed(name="Schein Bau GmbH", fn="654321b", vat="ATU87654321", **fields):
    return FakeCompany.objects.create(
        name=name, company_register_number=fn, vat_number=vat, date_listed=date(2026, 11, 4), **fields
    )


def synced(source=SyncLog.SOURCE_LISTED_PEOPLE):
    return SyncLog.objects.create(
        source=source, start_time=SYNCED, end_time=SYNCED, outcome=SyncLog.OUTCOME_SUCCESS, number_of_entries=1
    )


@pytest.mark.django_db
def test_req_func_080_sync_stores_the_people_of_each_listed_fn():
    """REQ-FUNC-080, REQ-FUNC-072: the people of every listed FN are stored with role and normalized name."""
    listed(fn="0654321b")
    listed(name="Ohne FN GmbH", fn="", vat="ATU11111111")
    asked = []

    def read(fn, key, deadline):
        asked.append(fn)
        return [Person("Ing. Max Schein", MANAGER)]

    log = sync_listed_people(read_people=read, key="test-key")
    assert log.outcome == SyncLog.OUTCOME_SUCCESS and log.number_of_entries == 1
    assert asked == ["654321b"]  # normalized; no lookup without an FN
    row = ListedCompanyPerson.objects.get()
    assert (row.company_register_number, row.name, row.normalized_name, row.role) == (
        "654321b",
        "Ing. Max Schein",
        "max schein",
        MANAGER,
    )


@pytest.mark.django_db
def test_req_rel_002_unread_extract_keeps_its_last_good_copy():
    """REQ-REL-002: an extract that can't be read keeps yesterday's people; the others are replaced."""
    listed(fn="654321b")
    listed(name="Zwei GmbH", fn="111111a", vat="ATU22222222")
    listed(name="Drei GmbH", fn="222222b", vat="ATU33333333")
    ListedCompanyPerson.objects.create(
        company_register_number="654321b", name="Max Schein", normalized_name="max schein"
    )
    ListedCompanyPerson.objects.create(
        company_register_number="111111a", name="Alt Person", normalized_name="alt person"
    )

    def read(fn, key, deadline):
        if fn == "654321b":
            raise SourceUnavailable("TIMEOUT")
        return []

    log = sync_listed_people(read_people=read, key="test-key")
    assert log.outcome == SyncLog.OUTCOME_SUCCESS
    assert "1 of 3 extracts not read" in log.error_message
    assert list(ListedCompanyPerson.objects.values_list("name", flat=True)) == ["Max Schein"]


@pytest.mark.django_db
def test_req_rel_002_firmenbuch_outage_fails_and_keeps_the_last_good_copy():
    """REQ-REL-002, REQ-FUNC-072: more than half unread is an outage: a failed log row, nothing replaced."""
    listed()
    ListedCompanyPerson.objects.create(
        company_register_number="654321b", name="Max Schein", normalized_name="max schein"
    )

    def read(fn, key, deadline):
        raise SourceUnavailable("HTTP_503")

    log = sync_listed_people(read_people=read, key="test-key")
    assert log.outcome == SyncLog.OUTCOME_FAILED
    assert log.error_message.startswith("TOO_MANY_UNREAD")
    assert ListedCompanyPerson.objects.count() == 1


@pytest.mark.django_db
def test_req_func_072_sync_without_key_fails_with_a_log_row(monkeypatch):
    """REQ-FUNC-072: without FIRMENBUCH_API_KEY the run fails with NOT_CONFIGURED and is logged."""
    log = sync_listed_people(read_people=mock.Mock())
    assert log.outcome == SyncLog.OUTCOME_FAILED
    assert log.error_message.startswith("NOT_CONFIGURED")


# --- Findings ---


def firmenbuch_result(*people, fn="123456a"):
    details = {"companyRegisterNumber": fn, "registeredName": "Partner Bau GmbH", "status": "active"}
    return CheckResult("inCompanyRegister", TRUE, "Firmenbuch", SYNCED, details=details, people=people)


def gisa_result(*people, matched_by="companyRegisterNumber"):
    details = {"matchedBy": matched_by, "licenses": []}
    return CheckResult("inBusinessLicenseRegister", TRUE, "GISA", SYNCED, details=details, people=people)


PARTNER = Partner(vat_number="ATU12345678")


@pytest.mark.django_db
def test_req_func_080_partner_sharing_a_manager_with_a_listed_company_is_reported():
    """REQ-FUNC-080: the SRS acceptance case: a manager of the partner manages a listed company → one finding with
    name, role and evidence."""
    listed()
    ListedCompanyPerson.objects.create(
        company_register_number="654321b", name="Max Schein", normalized_name="max schein", role=MANAGER
    )
    synced()
    findings = person_findings(PARTNER, [firmenbuch_result(Person("Ing. Max Schein", MANAGER))])
    assert findings == [
        {
            "finding": FINDING,
            "person": "Ing. Max Schein",
            "role": MANAGER,
            "roleSource": "Firmenbuch",
            "evidence": {
                "listedCompany": {
                    "name": "Schein Bau GmbH",
                    "vatNumber": "ATU87654321",
                    "companyRegisterNumber": "654321b",
                    "dateListed": "2026-11-04",
                },
                "linkedAs": MANAGER,
                "linkSource": "Firmenbuch",
                "matchedBy": "name",
                "dataTimestamp": "2026-12-20T03:20:00Z",
            },
        }
    ]


@pytest.mark.django_db
def test_req_func_080_license_holder_who_is_a_listed_person_is_reported():
    """REQ-FUNC-080: a GISA license holder who is on the BMF list as a person (sole trader) → finding."""
    listed(name="Schein Max", fn="", vat="ATU44444444", is_person=True)
    synced(SyncLog.SOURCE_BMF)
    [finding] = person_findings(PARTNER, [gisa_result(Person("Max Schein", HOLDER_ROLE))])
    assert (finding["person"], finding["role"], finding["roleSource"]) == ("Max Schein", HOLDER_ROLE, "GISA")
    assert finding["evidence"]["linkedAs"] == "listedPerson"
    assert finding["evidence"]["linkSource"] == "BMF"


@pytest.mark.django_db
def test_req_func_080_the_partners_own_entry_on_the_list_is_no_finding():
    """REQ-FUNC-080: the partner itself on the list is listedAsFakeCompany's answer, not a link to another company."""
    listed(fn="123456a", vat="ATU99999999")
    ListedCompanyPerson.objects.create(
        company_register_number="123456a", name="Max Schein", normalized_name="max schein"
    )
    synced()
    assert person_findings(PARTNER, [firmenbuch_result(Person("Max Schein", MANAGER), fn="123456a")]) == []


@pytest.mark.django_db
def test_req_func_080_people_of_an_unsure_match_never_give_a_finding():
    """REQ-FUNC-080: people from an AMBIGUOUS_MATCH or a GISA search by name may belong to another company."""
    listed(name="Max Schein", fn="", vat="ATU44444444", is_person=True)
    synced(SyncLog.SOURCE_BMF)
    ambiguous = CheckResult(
        "inCompanyRegister", UNKNOWN, "Firmenbuch", SYNCED, reason=AMBIGUOUS_MATCH, people=(Person("Max Schein", "x"),)
    )
    by_name = gisa_result(Person("Max Schein", HOLDER_ROLE), matched_by="name")
    assert person_findings(PARTNER, [ambiguous, by_name]) == []


@pytest.mark.django_db
def test_req_func_080_different_people_give_no_finding():
    """REQ-FUNC-080: nobody behind the partner is linked to a listed company → no findings."""
    listed()
    ListedCompanyPerson.objects.create(
        company_register_number="654321b", name="Max Schein", normalized_name="max schein"
    )
    synced()
    synced(SyncLog.SOURCE_BMF)
    assert person_findings(PARTNER, [firmenbuch_result(Person("Eva Muster", MANAGER))]) == []


@pytest.mark.django_db
def test_req_func_080_a_fault_in_the_findings_never_costs_the_check(caplog):
    """REQ-FUNC-080, REQ-REL-001: if the findings fail, the request still gets its checks, with no findings."""
    with mock.patch("checks.findings._findings", side_effect=RuntimeError("bug")):
        assert person_findings(PARTNER, [firmenbuch_result(Person("Max Schein", MANAGER))]) == []
    assert "Person-based risk findings failed" in caplog.text


# --- In the response and on the result page ---


@pytest.fixture
def shared_manager(keys):
    """A listed company managed by Max Schein, who also manages the partner (Firmenbuch, mocked)."""
    listed()
    ListedCompanyPerson.objects.create(
        company_register_number="654321b", name="Max Schein", normalized_name="max schein", role=MANAGER
    )
    synced()
    synced(SyncLog.SOURCE_BMF)

    def found(self, *args):
        return firmenbuch_result(Person("Max Schein", MANAGER))

    with (
        mock.patch.object(FirmenbuchAdapter, "_by_fn", found),
        mock.patch.object(FirmenbuchAdapter, "_by_name", found),
        mock.patch.object(GisaAdapter, "_by_fn", lambda self, *a: gisa_result()),
        mock.patch.object(GisaAdapter, "_by_name", lambda self, *a: gisa_result()),
    ):
        yield


@pytest.mark.django_db
def test_req_func_082_findings_are_separate_entries_without_score_and_leave_the_summary_alone(
    client,
    vies,  # noqa: F811
    shared_manager,
):
    """REQ-FUNC-082: the response has `findings` next to `checks`, no score, and allChecksPassed as the checks say."""
    client.force_login(make_user(is_request_user=True))
    body = post(client, {"vatNumber": "ATU12345678"}).json()
    assert [f["person"] for f in body["findings"]] == ["Max Schein"]
    assert not any("score" in key.lower() for key in body)
    assert all("finding" not in check for check in body["checks"])
    assert body["allChecksPassed"] == all_checks_passed(body["checks"])
    stored = CheckRequest.objects.get(pk=body["requestId"])
    assert stored.findings == body["findings"]
    assert stored.all_checks_passed == body["allChecksPassed"]


@pytest.mark.django_db
def test_req_func_082_a_request_without_findings_has_an_empty_list(client, vies):  # noqa: F811
    """REQ-FUNC-082: no findings → `findings: []`, so "none found" is visible; the summary is unaffected."""
    client.force_login(make_user(is_request_user=True))
    body = post(client, {"vatNumber": "ATU12345678"}).json()
    assert body["findings"] == []


@pytest.mark.django_db
def test_req_func_082_old_requests_have_no_findings_key(client):
    """REQ-FUNC-051, REQ-FUNC-082: a request stored before SCRUM-39 keeps its shape; nothing is filled in afterwards."""
    user = make_user(is_request_user=True, is_review_user=True)
    old = CheckRequest.objects.create(
        organization=user.organization,
        requested_by=user,
        requested_by_name="Anna",
        channel=CheckRequest.CHANNEL_API,
        vat_number="ATU12345678",
        received_at=timezone.now(),
        completed_at=timezone.now(),
    )
    client.force_login(user)
    assert "findings" not in client.get(f"/api/v1/checks/{old.pk}").json()
    assert "Risk findings" not in client.get(reverse("check_detail", args=[old.pk])).content.decode()


@pytest.mark.django_db
def test_req_func_080_result_page_shows_the_finding_with_its_evidence(client, vies, shared_manager):  # noqa: F811
    """REQ-FUNC-080, REQ-FUNC-046: the page shows person, role, listed company and how they are linked."""
    client.force_login(make_user(is_request_user=True))
    request_id = post(client, {"vatNumber": "ATU12345678"}).json()["requestId"]
    page = client.get(reverse("check_detail", args=[request_id])).content.decode()
    assert "Risk findings" in page
    for text in ("Max Schein", "Schein Bau GmbH", "FN 654321b", "2026-12-20T03:20:00Z", "name"):
        assert text in page
