"""The detail page of one stored check request (SCRUM-90). VIES and HFU are mocked; no test calls a real source."""

import uuid
from datetime import UTC, datetime, timedelta
from unittest import mock

import pytest
from django.urls import reverse

from accounts.models import User
from checks import results
from checks.models import CheckRequest, CheckRequestResult
from checks.results import CheckResult, Partner
from checks.views import store_check_request
from tests.test_check_list import make_organization, make_request, make_user
from tests.test_checks_api import vies_answer

FORM_URL = reverse("check_form")


@pytest.fixture
def vies():
    with mock.patch("checks.sources.http.requests.post", return_value=vies_answer()) as post:
        yield post


@pytest.fixture(autouse=True)
def hfu():
    with mock.patch("checks.sources.hfu.query_hfu", return_value={"dienstgeber": False, "epu": False}) as query:
        yield query


def detail_url(check_request):
    return reverse("check_detail", args=[check_request.id])


@pytest.fixture
def organization(db):
    return make_organization("Beispiel Bau GmbH", "ATU11111111")


@pytest.fixture
def reviewer(organization):
    return make_user("review@example.com", organization, is_review_user=True, first_name="Rita", last_name="Review")


@pytest.fixture
def requester(organization):
    return make_user("anna@example.com", organization, is_request_user=True, first_name="Anna", last_name="Beispiel")


@pytest.fixture
def full_request(organization, requester):
    """A request with every optional input and result field filled in."""
    received_at = datetime(2026, 11, 20, 9, 0, 0, tzinfo=UTC)
    check_request = CheckRequest.objects.create(
        organization=organization,
        requested_by=requester,
        requested_by_name="Anna Beispiel",
        channel=CheckRequest.CHANNEL_API,
        token_name="ERP prod",
        vat_number="ATU12345678",
        company_name="Muster Bau GmbH",
        company_register_number="123456a",
        address="Hauptstraße 1\n3500 Krems",
        required_license_codes=["A1", "B2"],
        reference="PO-4711",
        received_at=received_at,
        completed_at=received_at + timedelta(seconds=4),
        all_checks_passed=False,
    )
    CheckRequestResult.objects.create(
        request=check_request,
        position=0,
        check_name="vatValid",
        result="TRUE",
        source="VIES",
        data_timestamp=received_at + timedelta(seconds=2),
        details={"requestIdentifier": "WAPIAAAAZ1"},
    )
    CheckRequestResult.objects.create(
        request=check_request,
        position=1,
        check_name="listedAsFakeCompany",
        result="UNKNOWN",
        reason="SOURCE_UNAVAILABLE",
        source="BMF",
        data_timestamp=datetime(2026, 11, 20, 3, 0, 4, tzinfo=UTC),
        stale=True,
    )
    return check_request


def get_detail(client, user, check_request):
    client.force_login(user)
    return client.get(detail_url(check_request))


# Content (REQ-FUNC-054, REQ-FUNC-050)


def test_detail_page_shows_every_stored_field(client, reviewer, full_request):
    """REQ-FUNC-054, REQ-FUNC-050: every stored field of the request and its results is on the page."""
    response = get_detail(client, reviewer, full_request)

    assert response.status_code == 200
    page = response.content.decode()
    for text in [
        str(full_request.id),
        "2026-11-20T09:00:00Z",  # received
        "2026-11-20T09:00:04Z",  # completed
        "Beispiel Bau GmbH",  # organization
        "Anna Beispiel",
        "api",
        "ERP prod",  # token name, never its value
        "PO-4711",
        "Muster Bau GmbH",
        "ATU12345678",
        "123456a",
        "Hauptstraße 1<br>3500 Krems",
        "A1, B2",
        "vatValid",
        "2026-11-20T09:00:02Z",  # data timestamp of a live source
        "WAPIAAAAZ1",  # reference the source returned
        "listedAsFakeCompany",
        "SOURCE_UNAVAILABLE",
        "2026-11-20T03:00:04Z",  # sync timestamp of a list source
        "All checks passed: no",
    ]:
        assert text in page, text


def test_detail_page_shows_who_made_the_request(client, reviewer, full_request):
    """REQ-FUNC-054: the page names the requesting user, with the email address while the user exists."""
    page = get_detail(client, reviewer, full_request).content.decode()

    assert "Anna Beispiel (anna@example.com)" in page


def test_requester_name_stays_after_the_user_is_deleted(client, reviewer, requester, full_request):
    """REQ-FUNC-054, REQ-FUNC-050: the stored name remains as evidence and the page says the user was deleted."""
    requester.delete()

    page = get_detail(client, reviewer, full_request).content.decode()

    assert "Anna Beispiel (user deleted)" in page


def test_detail_page_carries_the_disclaimer(client, reviewer, full_request):
    """REQ-FUNC-048: the detail page states that results are informational and carry no liability."""
    assert "carries no liability" in get_detail(client, reviewer, full_request).content.decode()


def test_list_links_to_the_detail_page(client, reviewer, full_request):
    """REQ-FUNC-054: a Review User opens a request from the list."""
    client.force_login(reviewer)

    assert f'href="{detail_url(full_request)}"' in client.get(reverse("check_list")).content.decode()


# allChecksPassed is stored with the request (REQ-FUNC-047, REQ-FUNC-051)


def test_all_checks_passed_is_stored_when_the_request_is_stored(requester):
    """REQ-FUNC-047, REQ-FUNC-051: the summary is worked out once and stored with the request."""
    now = datetime(2026, 11, 20, 9, 0, tzinfo=UTC)
    passed = [CheckResult(check="vatValid", result="TRUE", source="VIES", data_timestamp=now)]
    failed = [CheckResult(check="vatValid", result="UNKNOWN", reason="SOURCE_UNAVAILABLE", source="VIES")]
    partner = Partner(vat_number="ATU12345678")

    assert store_check_request(requester, partner, "", passed, now, CheckRequest.CHANNEL_WEB).all_checks_passed is True
    assert store_check_request(requester, partner, "", failed, now, CheckRequest.CHANNEL_WEB).all_checks_passed is False


def test_stored_summary_is_shown_even_if_the_rule_changes(client, reviewer, requester, monkeypatch):
    """REQ-FUNC-051, REQ-FUNC-047: a later change of the expected values doesn't change an old request's page."""
    received_at = datetime(2026, 11, 20, 9, 0, tzinfo=UTC)
    stored = CheckRequest.objects.create(
        organization=reviewer.organization,
        requested_by=requester,
        requested_by_name="Anna Beispiel",
        channel=CheckRequest.CHANNEL_WEB,
        vat_number="ATU12345678",
        received_at=received_at,
        completed_at=received_at,
        all_checks_passed=True,
    )
    CheckRequestResult.objects.create(request=stored, position=0, check_name="vatValid", result="TRUE", source="VIES")
    monkeypatch.setitem(results.EXPECTED_VALUES, "vatValid", "FALSE")

    page = get_detail(client, reviewer, stored).content.decode()

    assert "All checks passed: yes" in page


def test_old_request_without_stored_summary_shows_a_dash(client, reviewer, requester):
    """REQ-FUNC-051, REQ-FUNC-047: requests stored before the summary was recorded are not filled in afterwards."""
    old = make_request(reviewer.organization, requester)

    page = get_detail(client, reviewer, old).content.decode()

    assert "All checks passed: –" in page
    assert "allChecksPassed" not in old.to_json()


# Permissions and tenant isolation (SRS Appendix A)


def test_org_admin_opens_any_request_of_the_organization(client, organization, full_request):
    """REQ-FUNC-054, REQ-FUNC-012: Org Admins see every request of their organization."""
    admin = make_user("admin@example.com", organization, is_org_admin=True)

    assert get_detail(client, admin, full_request).status_code == 200


def test_request_user_opens_own_request(client, requester, full_request):
    """REQ-FUNC-055: a Request User sees the status and results of their own requests."""
    response = get_detail(client, requester, full_request)

    assert response.status_code == 200
    assert "← All checks" not in response.content.decode()  # no list for plain Request Users (Appendix A)


def test_request_user_gets_404_for_a_colleagues_request(client, organization, full_request):
    """REQ-FUNC-055, REQ-FUNC-013: a plain Request User doesn't see other users' requests, not even that they exist."""
    colleague = make_user("colleague@example.com", organization, is_request_user=True)

    assert get_detail(client, colleague, full_request).status_code == 404


def test_request_of_another_organization_answers_404(client, full_request):
    """REQ-FUNC-013: a user of organization B gets 404 for a request of organization A."""
    other_org = make_organization("Andere Bau GmbH", "ATU22222222")
    other_reviewer = make_user("other@example.com", other_org, is_review_user=True, is_org_admin=True)

    response = get_detail(client, other_reviewer, full_request)

    assert response.status_code == 404
    assert "Muster Bau" not in response.content.decode()


def test_unknown_request_id_answers_404(client, reviewer):
    """REQ-FUNC-013: an ID that doesn't exist looks the same as one of another organization."""
    client.force_login(reviewer)

    assert client.get(reverse("check_detail", args=[uuid.uuid4()])).status_code == 404


def test_super_admin_never_sees_request_content(client, full_request):
    """REQ-FUNC-063: the Super Admin gets no request content."""
    super_admin = User.objects.create_superuser(email="super@example.com", password="StrongPassword123!")

    response = get_detail(client, super_admin, full_request)

    assert response.status_code == 403
    assert "Muster Bau" not in response.content.decode()


def test_anonymous_user_is_sent_to_login(client, full_request):
    """REQ-FUNC-012: without login the page is not shown."""
    response = client.get(detail_url(full_request))

    assert response.status_code == 302
    assert response.url.startswith(reverse("oidc_authentication_init"))


# Web form: POST → redirect → detail page (review of SCRUM-85)


def test_form_redirects_to_the_stored_request(client, requester, vies):
    """REQ-FUNC-042, REQ-FUNC-054: after storing, the form sends the user to the stored request's page."""
    client.force_login(requester)

    response = client.post(FORM_URL, {"vatNumber": "ATU12345678"})

    stored = CheckRequest.objects.get()
    assert response.status_code == 302
    assert response.url == detail_url(stored)
    assert stored.all_checks_passed is not None


def test_reloading_the_result_page_does_not_store_a_second_request(client, requester, vies):
    """REQ-FUNC-041: reloading the result page after the form only reads the stored request, it doesn't rerun it."""
    client.force_login(requester)
    result_url = client.post(FORM_URL, {"vatNumber": "ATU12345678"}).url

    for _ in range(2):
        assert client.get(result_url).status_code == 200

    assert CheckRequest.objects.count() == 1
    assert vies.call_count == 1
