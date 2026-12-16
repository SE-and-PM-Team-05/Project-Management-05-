"""The filtered check list as one report in JSON and HTML, in the browser and through the API (SCRUM-91)."""

import time
from datetime import UTC, datetime, timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from accounts.models import ApiToken, User
from checks.listing import PAGE_SIZE
from checks.models import CheckRequest, CheckRequestResult
from tests.test_check_list import make_organization, make_request, make_user

REPORT_URL = reverse("check_report")
API_URL = "/api/v1/checks"


@pytest.fixture
def organization(db):
    return make_organization("Beispiel Bau GmbH", "ATU11111111")


@pytest.fixture
def reviewer(organization):
    return make_user("review@example.com", organization, is_review_user=True, first_name="Rita", last_name="Review")


@pytest.fixture
def requester(organization):
    return make_user("anna@example.com", organization, is_request_user=True, first_name="Anna", last_name="Beispiel")


def report_ids(report):
    return [entry["requestId"] for entry in report["requests"]]


def add_many(organization, user, count, results_per_request=4):
    """`count` stored requests with results, created in two queries."""
    start = datetime(2026, 11, 1, tzinfo=UTC)
    requests = CheckRequest.objects.bulk_create(
        CheckRequest(
            organization=organization,
            requested_by=user,
            requested_by_name="Anna Beispiel",
            channel=CheckRequest.CHANNEL_API,
            token_name="ERP prod",
            vat_number=f"ATU{10000000 + number}",
            company_name=f"Partner {number} GmbH",
            received_at=start + timedelta(minutes=number),
            completed_at=start + timedelta(minutes=number, seconds=3),
            all_checks_passed=number % 2 == 0,
        )
        for number in range(count)
    )
    checks = ["vatValid", "nameMatchesVat", "listedAsFakeCompany", "onHfuList"][:results_per_request]
    CheckRequestResult.objects.bulk_create(
        CheckRequestResult(
            request=check_request,
            position=position,
            check_name=check,
            result="TRUE",
            source="VIES",
            data_timestamp=check_request.received_at,
            details={"registeredName": check_request.company_name.upper()},
        )
        for check_request in requests
        for position, check in enumerate(checks)
    )
    return requests


# Web report (REQ-FUNC-053)


def test_web_report_contains_every_matching_request_not_one_page(client, reviewer, requester):
    """REQ-FUNC-053: one call returns all matching requests, also more than one page of the list."""
    add_many(reviewer.organization, requester, PAGE_SIZE + 5, results_per_request=1)
    client.force_login(reviewer)

    response = client.get(REPORT_URL)

    assert response.status_code == 200
    assert len(response.context["report"]["requests"]) == PAGE_SIZE + 5
    assert "Partner 54 GmbH" in response.content.decode() and "Partner 0 GmbH" in response.content.decode()


def test_web_report_as_json_is_a_file_with_every_field(client, reviewer, requester):
    """REQ-FUNC-053, REQ-FUNC-045: the JSON report holds each request in the shape of Appendix B, as a download."""
    check_request = make_request(
        reviewer.organization,
        requester,
        results=(
            ("vatValid", "UNKNOWN", "SOURCE_UNAVAILABLE"),
            ("nameMatchesVat", "TRUE", "", {"registeredName": "X"}),
        ),
    )
    client.force_login(reviewer)

    response = client.get(REPORT_URL, {"format": "json"})

    assert response.status_code == 200
    assert response["Content-Disposition"].startswith('attachment; filename="bizpartnercheck-report-')
    report = response.json()
    assert report["organization"] == "Beispiel Bau GmbH"
    assert report["count"] == 1
    assert report["filters"] == {}
    assert report["requests"] == [check_request.to_json()]
    assert report["requests"][0]["checks"][1]["details"] == {"registeredName": "X"}
    assert "carries no liability" in report["disclaimer"]  # REQ-FUNC-048


def test_web_report_uses_the_list_filters_and_order(client, reviewer, requester):
    """REQ-FUNC-053, REQ-FUNC-052: the report is the filtered list, in the list's order, with the filters named."""
    org = reviewer.organization
    beta = make_request(org, requester, company_name="Beta Bau", received_at=datetime(2026, 11, 2, tzinfo=UTC))
    alpha = make_request(org, requester, company_name="Alpha Bau", received_at=datetime(2026, 11, 3, tzinfo=UTC))
    make_request(org, requester, company_name="Andere OG", received_at=datetime(2026, 11, 4, tzinfo=UTC))
    client.force_login(reviewer)

    report = client.get(REPORT_URL, {"format": "json", "company_name": "bau", "sort": "name", "vat_number": "atu 1"})

    report = report.json()
    assert report_ids(report) == [str(alpha.id), str(beta.id)]
    assert report["filters"] == {"companyName": "bau", "vatNumber": "ATU1"}
    assert report["sort"] == "name"


def test_web_report_shows_unknown_with_its_reason(client, reviewer, requester):
    """REQ-FUNC-053: results are reported as stored; UNKNOWN keeps its reason and is not a pass or a fail."""
    make_request(reviewer.organization, requester, results=(("vatValid", "UNKNOWN", "SOURCE_UNAVAILABLE"),))
    client.force_login(reviewer)

    page = client.get(REPORT_URL).content.decode()

    assert '<span class="result result-unknown">' in page
    assert 'UNKNOWN<span class="visually-hidden"> (could not be checked)</span></span> / SOURCE_UNAVAILABLE' in page
    assert "carries no liability" in page  # REQ-FUNC-048


def test_invalid_web_filters_answer_400(client, reviewer):
    """REQ-FUNC-053, REQ-INT-012: invalid filters list nothing, as a page or as a JSON error."""
    client.force_login(reviewer)

    assert client.get(REPORT_URL, {"date_from": "2026-11-12", "date_to": "2026-11-10"}).status_code == 400
    response = client.get(REPORT_URL, {"format": "json", "date_from": "not a date"})
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "INVALID_INPUT"
    assert "date_from" in response.json()["error"]["fields"]


def test_check_list_links_to_the_report_with_its_filters(client, reviewer, requester):
    """REQ-FUNC-053: the list offers its current filters as a printable and a JSON report."""
    make_request(reviewer.organization, requester)
    client.force_login(reviewer)

    page = client.get(reverse("check_list"), {"company_name": "muster", "page": "1"}).content.decode()

    assert f'href="{REPORT_URL}?company_name=muster"' in page
    assert f'href="{REPORT_URL}?company_name=muster&amp;format=json"' in page


def test_user_without_any_role_gets_no_web_report(client, organization, requester):
    """REQ-FUNC-012: a member without a role gets no report (SRS Appendix A)."""
    make_request(organization, requester)
    client.force_login(make_user("norole@example.com", organization))

    assert client.get(REPORT_URL).status_code == 403
    assert client.get(REPORT_URL, {"format": "json"}).status_code == 403


def test_super_admin_gets_no_web_report(client, organization, requester):
    """REQ-FUNC-063: the Super Admin never sees request content."""
    make_request(organization, requester, company_name="Secret Partner GmbH")
    client.force_login(User.objects.create_superuser(email="super@example.com", password="StrongPassword123!"))

    response = client.get(REPORT_URL)

    assert response.status_code == 403
    assert "Secret Partner" not in response.content.decode()


def test_anonymous_user_is_sent_to_login(client, db):
    """REQ-FUNC-012: without login there is no report."""
    response = client.get(REPORT_URL)

    assert response.status_code == 302
    assert response.url.startswith(reverse("oidc_authentication_init"))


def test_web_report_never_contains_another_organizations_requests(client, reviewer, requester):
    """REQ-FUNC-013: the report only holds requests of the user's own organization."""
    own = make_request(reviewer.organization, requester)
    other_org = make_organization("Andere Bau GmbH", "ATU22222222")
    make_request(other_org, make_user("other@example.com", other_org, is_request_user=True), company_name="Fremd GmbH")
    client.force_login(reviewer)

    report = client.get(REPORT_URL, {"format": "json"}).json()

    assert report_ids(report) == [str(own.id)]


# API: GET /api/v1/checks (SRS 3.3, REQ-FUNC-053)


def test_api_lists_every_matching_request_as_json(client, reviewer, requester):
    """REQ-FUNC-053: GET /api/v1/checks returns all matching requests in one call, JSON by default."""
    add_many(reviewer.organization, requester, PAGE_SIZE + 5, results_per_request=1)
    client.force_login(reviewer)

    response = client.get(API_URL)

    assert response.status_code == 200
    assert response["Content-Type"] == "application/json"
    assert response.json()["count"] == PAGE_SIZE + 5
    assert "Accept" in response["Vary"]


def test_api_works_with_a_bearer_token(client, reviewer, requester):
    """REQ-FUNC-053, REQ-INT-011: customer software reads the report with an API token."""
    check_request = make_request(reviewer.organization, requester)
    _, value = ApiToken.issue(reviewer, "Audit export", created_by=reviewer)

    response = client.get(API_URL, HTTP_AUTHORIZATION=f"Bearer {value}")

    assert response.status_code == 200
    assert report_ids(response.json()) == [str(check_request.id)]


def test_api_filters_use_the_camel_case_names(client, reviewer, requester):
    """REQ-FUNC-053, REQ-FUNC-052: from, to, vatNumber, companyName, requestedBy, check, result and sort."""
    org = reviewer.organization
    match = make_request(
        org,
        requester,
        vat_number="ATU12345678",
        company_name="Muster Bau GmbH",
        received_at=datetime(2026, 11, 10, 12, tzinfo=UTC),
        results=(("vatValid", "FALSE", ""),),
    )
    make_request(
        org, requester, received_at=datetime(2026, 11, 10, 12, tzinfo=UTC), results=(("vatValid", "TRUE", ""),)
    )
    make_request(
        org, requester, received_at=datetime(2026, 11, 11, 12, tzinfo=UTC), results=(("vatValid", "FALSE", ""),)
    )
    client.force_login(reviewer)

    params = {
        "from": "2026-11-10",
        "to": "2026-11-10",
        "vatNumber": "atu123",
        "companyName": "muster",
        "requestedBy": "anna",
        "check": "vatValid",
        "result": "FALSE",
        "sort": "-received",
    }
    report = client.get(API_URL, params).json()

    assert report_ids(report) == [str(match.id)]
    assert report["filters"] == {
        "from": "2026-11-10",
        "to": "2026-11-10",
        "vatNumber": "ATU123",
        "companyName": "muster",
        "requestedBy": "anna",
        "check": "vatValid",
        "result": "FALSE",
    }


def test_api_rejects_unknown_parameters(client, reviewer):
    """REQ-INT-012: a misspelt filter is a 400 with field errors, not silently a report of everything."""
    client.force_login(reviewer)

    response = client.get(API_URL, {"vat_number": "ATU1"})

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "INVALID_INPUT"
    assert "vat_number" in response.json()["error"]["fields"]


def test_api_reports_invalid_values_with_the_api_names(client, reviewer):
    """REQ-INT-012: invalid values answer 400 with the field errors under the API's parameter names."""
    client.force_login(reviewer)

    response = client.get(API_URL, {"from": "2026-11-12", "to": "2026-11-10", "check": "vatValid"})

    assert response.status_code == 400
    assert set(response.json()["error"]["fields"]) == {"to", "check"}


def test_api_returns_the_printable_report_for_text_html(client, reviewer, requester):
    """REQ-FUNC-053, REQ-FUNC-046: a client that prefers HTML gets the same report as a printable page."""
    make_request(reviewer.organization, requester, company_name="Muster Bau GmbH")
    client.force_login(reviewer)

    response = client.get(API_URL, HTTP_ACCEPT="text/html")

    assert response.status_code == 200
    assert response["Content-Type"].startswith("text/html")
    assert "Check report" in response.content.decode() and "Muster Bau GmbH" in response.content.decode()


def test_api_without_login_answers_401(client, db):
    """REQ-INT-011, REQ-INT-012: the report needs authentication, with a JSON error body."""
    response = client.get(API_URL)

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "NOT_AUTHENTICATED"


def test_api_refuses_users_without_a_role_and_the_super_admin(client, organization, requester):
    """REQ-FUNC-012, REQ-FUNC-063: members without a role and the Super Admin get no report."""
    make_request(organization, requester)
    client.force_login(make_user("norole@example.com", organization))
    assert client.get(API_URL).json()["error"]["code"] == "PERMISSION_DENIED"

    client.force_login(User.objects.create_superuser(email="super@example.com", password="StrongPassword123!"))
    assert client.get(API_URL).status_code == 403


def test_api_report_never_contains_another_organizations_requests(client, requester):
    """REQ-FUNC-013: a user of organization B never gets organization A's requests, whatever the filters."""
    make_request(requester.organization, requester, vat_number="ATU12345678")
    other_org = make_organization("Andere Bau GmbH", "ATU22222222")
    other_reviewer = make_user("other@example.com", other_org, is_review_user=True)
    client.force_login(other_reviewer)

    report = client.get(API_URL, {"vatNumber": "ATU12345678"}).json()

    assert report["count"] == 0
    assert report["organization"] == "Andere Bau GmbH"


# Performance (REQ-PERF-003)


@pytest.mark.parametrize(
    ("url", "params"),
    [(API_URL, {}), (REPORT_URL, {}), (REPORT_URL, {"format": "json"})],
)
def test_1000_requests_load_within_2_seconds(client, reviewer, requester, url, params):
    """REQ-PERF-003: listing 1,000 stored requests (with 4 results each) takes less than 2 s."""
    add_many(reviewer.organization, requester, 1000)
    client.force_login(reviewer)
    client.get(url, params)  # warm-up: templates and database connection

    started = time.perf_counter()
    response = client.get(url, params)
    elapsed = time.perf_counter() - started

    assert response.status_code == 200
    assert elapsed < 2, f"{elapsed:.2f} s"


def test_report_query_count_does_not_grow_with_the_rows(client, reviewer, requester):
    """REQ-PERF-003: results and organization are loaded together, not one query per request."""
    client.force_login(reviewer)

    def queries_for_report():
        with CaptureQueriesContext(connection) as queries:
            assert client.get(API_URL).status_code == 200
        return len(queries)

    add_many(reviewer.organization, requester, 1)
    with_one = queries_for_report()
    add_many(reviewer.organization, requester, 30)

    assert queries_for_report() == with_one


# Strict filters of the report (SCRUM-98)


def test_api_check_without_result_answers_400_under_check(client, reviewer, requester):
    """REQ-FUNC-053, REQ-INT-012: `check` alone would be ignored, so it is a 400 with the error under `check`."""
    make_request(reviewer.organization, requester)
    client.force_login(reviewer)

    response = client.get(API_URL, {"check": "vatValid"})

    assert response.status_code == 400
    error = response.json()["error"]
    assert error["code"] == "INVALID_INPUT"
    assert set(error["fields"]) == {"check"}


@pytest.mark.parametrize("sort", ["foo", "received_at", "--name", "organization__name"])
def test_api_unknown_sort_answers_400_under_sort(client, reviewer, requester, sort):
    """REQ-FUNC-053, REQ-INT-012: an unknown sort key is a 400, not silently newest first."""
    make_request(reviewer.organization, requester)
    client.force_login(reviewer)

    response = client.get(API_URL, {"sort": sort})

    assert response.status_code == 400
    error = response.json()["error"]
    assert error["code"] == "INVALID_INPUT"
    assert set(error["fields"]) == {"sort"}


@pytest.mark.parametrize("sort", ["received", "-received", "vat", "-vat", "name", "-name", "user", "-user"])
def test_api_accepts_every_documented_sort_key(client, reviewer, requester, sort):
    """REQ-FUNC-053: every sort key the README documents is accepted and reported back."""
    make_request(reviewer.organization, requester)
    client.force_login(reviewer)

    response = client.get(API_URL, {"sort": sort})

    assert response.status_code == 200
    assert response.json()["sort"] == sort


@pytest.mark.parametrize(
    ("params", "field"),
    [({"check_name": "vatValid"}, "check_name"), ({"sort": "foo"}, "sort")],
)
def test_web_report_and_json_download_reject_the_same_input(client, reviewer, requester, params, field):
    """REQ-FUNC-053, REQ-INT-012: the web report and its JSON download answer 400 for the same cases as the API."""
    make_request(reviewer.organization, requester)
    client.force_login(reviewer)

    page = client.get(REPORT_URL, params)
    download = client.get(REPORT_URL, {**params, "format": "json"})

    assert page.status_code == 400
    assert download.status_code == 400
    assert set(download.json()["error"]["fields"]) == {field}


def test_list_stays_lenient_and_links_a_valid_report(client, reviewer, requester):
    """REQ-FUNC-052, REQ-FUNC-053: an old bookmark with an unknown sort still opens the list, and its report
    links carry the order the list really used, so they never lead to a 400."""
    make_request(reviewer.organization, requester)
    client.force_login(reviewer)

    response = client.get(reverse("check_list"), {"sort": "foo", "company_name": "muster"})

    assert response.status_code == 200
    page = response.content.decode()
    assert f'href="{REPORT_URL}?sort=-received&amp;company_name=muster"' in page
    assert client.get(f"{REPORT_URL}?sort=-received&company_name=muster").status_code == 200
