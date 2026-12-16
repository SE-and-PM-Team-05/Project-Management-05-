"""Request Users see only their own checks, in the web app and through the API (SCRUM-92, REQ-FUNC-055)."""

import uuid
from datetime import UTC, datetime

import pytest
from django.urls import reverse

from accounts.models import ApiToken, User
from tests.test_check_list import make_organization, make_request, make_user

LIST_URL = reverse("check_list")
REPORT_URL = reverse("check_report")
API_URL = "/api/v1/checks"


@pytest.fixture
def organization(db):
    return make_organization("Beispiel Bau GmbH", "ATU11111111")


@pytest.fixture
def anna(organization):
    return make_user("anna@example.com", organization, is_request_user=True, first_name="Anna", last_name="Beispiel")


@pytest.fixture
def bernd(organization):
    return make_user("bernd@example.com", organization, is_request_user=True, first_name="Bernd", last_name="Kollege")


@pytest.fixture
def checks(organization, anna, bernd):
    """Two requests of Anna, one of her colleague Bernd and one of another organization."""
    other_org = make_organization("Andere Bau GmbH", "ATU22222222")
    other = make_user("other@example.com", other_org, is_request_user=True, is_review_user=True)
    return {
        "anna_old": make_request(
            organization, anna, company_name="Anna Alt GmbH", received_at=datetime(2026, 11, 1, tzinfo=UTC)
        ),
        "anna_new": make_request(
            organization, anna, company_name="Anna Neu GmbH", received_at=datetime(2026, 11, 2, tzinfo=UTC)
        ),
        "bernd": make_request(organization, bernd, company_name="Bernd Partner GmbH"),
        "other_org": make_request(other_org, other, company_name="Fremd GmbH"),
    }


def ids(*requests):
    return [str(check_request.id) for check_request in requests]


def bearer(user):
    _, value = ApiToken.issue(user, "ERP", created_by=user)
    return {"HTTP_AUTHORIZATION": f"Bearer {value}"}


# Web app


def test_request_user_lists_only_own_checks(client, anna, checks):
    """REQ-FUNC-055, REQ-FUNC-052: a Request User's list holds their own requests, newest first, nobody else's."""
    client.force_login(anna)

    response = client.get(LIST_URL)

    assert response.status_code == 200
    assert [str(r.id) for r in response.context["page"]] == ids(checks["anna_new"], checks["anna_old"])
    page = response.content.decode()
    assert "My checks" in page
    assert "Bernd Partner" not in page and "Fremd GmbH" not in page


def test_filters_cannot_reach_a_colleagues_checks(client, anna, checks):
    """REQ-FUNC-055, REQ-FUNC-013: filtering for a colleague's request finds nothing for a Request User."""
    client.force_login(anna)

    response = client.get(LIST_URL, {"requested_by": "bernd", "company_name": "Bernd Partner"})

    assert list(response.context["page"]) == []


def test_request_user_without_checks_gets_own_empty_message(client, bernd, organization, anna):
    """REQ-FUNC-055: a Request User who started nothing is told so, even if colleagues have checks."""
    make_request(organization, anna)
    client.force_login(bernd)

    assert "You haven't started any checks yet." in client.get(LIST_URL).content.decode()


def test_request_user_report_holds_only_own_checks(client, anna, checks):
    """REQ-FUNC-055, REQ-FUNC-053: the web report (page and JSON) of a Request User covers only their requests."""
    client.force_login(anna)

    report = client.get(REPORT_URL, {"format": "json"}).json()
    page = client.get(REPORT_URL).content.decode()

    assert [entry["requestId"] for entry in report["requests"]] == ids(checks["anna_new"], checks["anna_old"])
    assert report["scope"] == "own"
    assert "only the checks you started yourself" in page
    assert "Bernd Partner" not in page


def test_review_user_report_covers_the_organization(client, organization, checks):
    """REQ-FUNC-053, REQ-FUNC-052: a Review User's report covers every request of the organization."""
    client.force_login(make_user("review@example.com", organization, is_review_user=True))

    report = client.get(REPORT_URL, {"format": "json"}).json()

    assert report["scope"] == "organization"
    assert report["count"] == 3


def test_review_and_request_roles_together_see_the_organization(client, organization, checks):
    """REQ-FUNC-052, REQ-FUNC-055: roles add up (SRS 2.5); with the Review role a Request User sees everything."""
    both = make_user("both@example.com", organization, is_request_user=True, is_review_user=True)
    client.force_login(both)

    response = client.get(LIST_URL)

    assert response.context["page"].paginator.count == 3
    assert "My checks" not in response.content.decode()


def test_detail_page_of_a_colleagues_check_answers_404(client, anna, checks):
    """REQ-FUNC-055, REQ-FUNC-013: a Request User can't open a colleague's request, not even learn it exists."""
    client.force_login(anna)

    assert client.get(reverse("check_detail", args=[checks["anna_new"].id])).status_code == 200
    assert client.get(reverse("check_detail", args=[checks["bernd"].id])).status_code == 404


# API: list (GET /api/v1/checks)


def test_api_list_of_a_request_user_holds_only_own_checks(client, anna, checks):
    """REQ-FUNC-055: through the API a Request User gets the status and results of their own requests only."""
    response = client.get(API_URL, **bearer(anna))

    assert response.status_code == 200
    report = response.json()
    assert [entry["requestId"] for entry in report["requests"]] == ids(checks["anna_new"], checks["anna_old"])
    assert report["scope"] == "own"
    assert report["requests"][0]["checks"]  # status and results are included


def test_api_list_filters_stay_within_own_checks(client, anna, checks):
    """REQ-FUNC-055, REQ-FUNC-013: API filters never reach a colleague's or another organization's requests."""
    for params in ({"requestedBy": "bernd"}, {"companyName": "Fremd"}, {"vatNumber": "ATU"}):
        report = client.get(API_URL, params, **bearer(anna)).json()
        assert {entry["requestId"] for entry in report["requests"]} <= set(
            ids(checks["anna_new"], checks["anna_old"])
        ), params


# API: one request (GET /api/v1/checks/{id})


def detail(check_request):
    return f"{API_URL}/{check_request.id}"


def test_api_detail_returns_own_check_in_the_post_shape(client, anna, checks):
    """REQ-FUNC-055, REQ-FUNC-045: GET /api/v1/checks/{id} returns the stored request like the POST response."""
    response = client.get(detail(checks["anna_new"]), **bearer(anna))

    assert response.status_code == 200
    body = response.json()
    assert body == {**checks["anna_new"].to_json(), "disclaimer": body["disclaimer"]}
    assert "carries no liability" in body["disclaimer"]  # REQ-FUNC-048
    assert "Accept" in response["Vary"]


def test_api_detail_of_a_colleagues_check_answers_404(client, anna, checks):
    """REQ-FUNC-055, REQ-FUNC-013: a colleague's request looks like one that doesn't exist."""
    response = client.get(detail(checks["bernd"]), **bearer(anna))

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "NOT_FOUND"
    assert "Bernd" not in response.content.decode()


@pytest.mark.parametrize("key", ["bernd", "anna_new"])
def test_api_detail_for_review_users_covers_the_organization(client, organization, checks, key):
    """REQ-FUNC-054, REQ-FUNC-052: Review Users read every request of their organization through the API."""
    reviewer = make_user("review@example.com", organization, is_review_user=True)

    assert client.get(detail(checks[key]), **bearer(reviewer)).status_code == 200


def test_api_detail_of_another_organization_answers_404(client, organization, checks):
    """REQ-FUNC-013: a user of organization A gets 404 for a request of organization B."""
    reviewer = make_user("review@example.com", organization, is_review_user=True, is_org_admin=True)

    assert client.get(detail(checks["other_org"]), **bearer(reviewer)).status_code == 404


def test_api_detail_of_an_unknown_id_answers_404(client, anna, checks):
    """REQ-FUNC-013, REQ-INT-012: an unknown ID gets the same JSON 404."""
    response = client.get(f"{API_URL}/{uuid.uuid4()}", **bearer(anna))

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "NOT_FOUND"


def test_api_detail_returns_the_printable_page_for_text_html(client, anna, checks):
    """REQ-FUNC-046, REQ-FUNC-055: a client that prefers HTML gets the printable result page."""
    client.force_login(anna)

    response = client.get(detail(checks["anna_new"]), HTTP_ACCEPT="text/html")

    assert response.status_code == 200
    assert "Partner check" in response.content.decode() and "Anna Neu GmbH" in response.content.decode()


def test_api_detail_needs_authentication_and_a_role(client, organization, checks):
    """REQ-INT-011, REQ-FUNC-012, REQ-FUNC-063: 401 without login; 403 without a role and for the Super Admin."""
    assert client.get(detail(checks["anna_new"])).status_code == 401

    client.force_login(make_user("norole@example.com", organization))
    assert client.get(detail(checks["anna_new"])).json()["error"]["code"] == "PERMISSION_DENIED"

    client.force_login(User.objects.create_superuser(email="super@example.com", password="StrongPassword123!"))
    response = client.get(detail(checks["anna_new"]))
    assert response.status_code == 403
    assert "Anna Neu" not in response.content.decode()


def test_api_detail_cannot_change_or_delete_a_check(client, anna, checks):
    """REQ-FUNC-051, REQ-INT-012: the stored request can only be read or, by an Org Admin, deleted (SCRUM-103);
    changing methods answer 405 JSON, and a Request User's DELETE answers 403."""
    for method in ("put", "patch", "post"):
        response = getattr(client, method)(
            detail(checks["anna_new"]), {"companyName": "Changed"}, content_type="application/json", **bearer(anna)
        )
        assert response.status_code == 405, method
        assert response["Allow"] == "GET, DELETE"
        assert response.json()["error"]["code"] == "METHOD_NOT_ALLOWED"
    response = client.delete(detail(checks["anna_new"]), **bearer(anna))
    assert response.status_code == 403
    checks["anna_new"].refresh_from_db()
    assert checks["anna_new"].company_name == "Anna Neu GmbH"
