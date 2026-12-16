"""SCRUM-103: Org Admins delete old checks completely, on the web and through the API.

REQ-FUNC-060 (delete one or many after confirmation; a deleted request is 404 and gone from the database),
REQ-COMP-002 (nothing of a deleted request remains), REQ-FUNC-061 (one content-free audit entry per deletion),
REQ-FUNC-051 (deleting is the only change; updates stay blocked), REQ-FUNC-013 (only the own organization).
No test calls a real source; the requests are stored directly.
"""

import json
import uuid
from datetime import UTC, datetime

import pytest
from django.urls import reverse

from accounts.models import ApiToken
from audit.models import AuditEntry
from checks.models import CheckRequest, CheckRequestResult
from tests.test_check_list import make_organization, make_request, make_user

DELETE = reverse("delete_checks")
LIST = reverse("check_list")
Action = AuditEntry.Action


def day(d, hour=9):
    return datetime(2026, 11, d, hour, tzinfo=UTC)


def api_url(check_request):
    return reverse("api_check_detail", args=[check_request.id])


def bearer(value):
    return {"HTTP_AUTHORIZATION": f"Bearer {value}"}


@pytest.fixture
def organization(db):
    return make_organization("Beispiel Bau GmbH", "ATU11111111")


@pytest.fixture
def other_organization(db):
    return make_organization("Andere Bau GmbH", "ATU22222222")


@pytest.fixture
def admin(organization):
    return make_user("admin@beispielbau.at", organization, is_org_admin=True)


@pytest.fixture
def requester(organization):
    return make_user("anna@beispielbau.at", organization, is_request_user=True)


@pytest.fixture
def checks(organization, requester):
    """Three requests on 3, 10 and 17 November, each with two results."""
    results = (("vatValid", "TRUE", ""), ("nameMatchesVat", "FALSE", ""))
    return [
        make_request(organization, requester, vat_number=vat, company_name=name, received_at=day(d), results=results)
        for d, vat, name in [
            (3, "ATU10000001", "Alpha Bau GmbH"),
            (10, "ATU10000002", "Beta Bau GmbH"),
            (17, "ATU10000003", "Gamma Bau GmbH"),
        ]
    ]


@pytest.fixture
def foreign_check(other_organization):
    owner = make_user("bob@anderebau.at", other_organization, is_request_user=True)
    return make_request(other_organization, owner, vat_number="ATU20000001", received_at=day(10))


def exists(check_request):
    return CheckRequest.objects.filter(pk=check_request.pk).exists()


def only_deletion_entry():
    found = list(AuditEntry.objects.filter(action=Action.CHECKS_DELETED))
    assert len(found) == 1, found
    return found[0]


# --- Web: selection ---


def test_selection_asks_for_confirmation_and_deletes_nothing_yet(client, admin, checks):
    """REQ-FUNC-060: sending a selection only shows the confirmation page with what would be deleted."""
    client.force_login(admin)
    response = client.post(DELETE, {"ids": [checks[0].id, checks[2].id]})

    assert response.status_code == 200
    page = response.content.decode()
    assert "You are about to delete 2 checks, received from 2026-11-03 to 2026-11-17 (UTC)." in page
    assert "Alpha Bau GmbH" in page and "Gamma Bau GmbH" in page and "Beta Bau GmbH" not in page
    assert 'name="confirm"' in page and 'name="expected" value="2"' in page
    assert CheckRequest.objects.count() == 3
    assert not AuditEntry.objects.filter(action=Action.CHECKS_DELETED).exists()


def test_single_check_is_deleted_completely_after_confirmation(client, admin, checks):
    """REQ-FUNC-060, REQ-COMP-002: one confirmed check is gone with its results; the detail page answers 404."""
    client.force_login(admin)
    target = checks[1]

    response = client.post(DELETE, {"ids": [target.id], "expected": 1, "confirm": "yes"})

    assert response.status_code == 302 and response.url == LIST
    assert not exists(target)
    assert not CheckRequestResult.objects.filter(request_id=target.id).exists()
    assert CheckRequestResult.objects.count() == 4  # the other two requests keep theirs
    assert client.get(LIST).content.decode().count("1 check deleted.") == 1  # once, at the top (SCRUM-75)
    assert client.get(reverse("check_detail", args=[target.id])).status_code == 404


def test_bulk_selection_is_deleted_after_confirmation(client, admin, checks):
    """REQ-FUNC-060: several selected checks are deleted together; the others stay."""
    client.force_login(admin)
    client.post(DELETE, {"ids": [checks[0].id, checks[1].id], "expected": 2, "confirm": "yes"})
    assert list(CheckRequest.objects.all()) == [checks[2]]


def test_selection_with_another_organizations_check_deletes_nothing(client, admin, checks, foreign_check):
    """REQ-FUNC-060, REQ-FUNC-013: a selected ID of another organization answers 404, and nothing is deleted."""
    client.force_login(admin)
    for data in ({"ids": [foreign_check.id]}, {"ids": [checks[0].id, foreign_check.id], "confirm": "yes"}):
        assert client.post(DELETE, data).status_code == 404
    assert CheckRequest.objects.count() == 4
    assert not AuditEntry.objects.filter(action=Action.CHECKS_DELETED).exists()


def test_malformed_or_unknown_id_answers_404(client, admin, checks):
    """REQ-FUNC-060: an ID that is no request of the organization answers 404."""
    client.force_login(admin)
    assert client.post(DELETE, {"ids": ["not-a-uuid"], "confirm": "yes"}).status_code == 404
    assert client.post(DELETE, {"ids": [uuid.uuid4()], "confirm": "yes"}).status_code == 404
    assert CheckRequest.objects.count() == 3


# --- Web: date range ---


def test_date_range_is_deleted_after_confirmation(client, admin, checks, foreign_check):
    """REQ-FUNC-060: every own check in the date range (UTC days, inclusive) goes; others and other orgs stay."""
    client.force_login(admin)
    data = {"date_from": "2026-11-01", "date_to": "2026-11-10"}

    page = client.post(DELETE, data).content.decode()
    assert "You are about to delete 2 checks" in page
    client.post(DELETE, {**data, "expected": 2, "confirm": "yes"})

    assert not exists(checks[0]) and not exists(checks[1])
    assert exists(checks[2]) and exists(foreign_check)


def test_date_range_with_only_an_end_date_deletes_everything_before(client, admin, checks):
    """REQ-FUNC-060: "older than" works with only the end date."""
    client.force_login(admin)
    client.post(DELETE, {"date_to": "2026-11-16", "expected": 2, "confirm": "yes"})
    assert list(CheckRequest.objects.all()) == [checks[2]]


@pytest.mark.parametrize(
    "data",
    [{}, {"date_from": "2026-11-20", "date_to": "2026-11-01"}, {"date_from": "yesterday"}],
    ids=["no-dates", "reversed", "malformed"],
)
def test_invalid_date_range_deletes_nothing(client, admin, checks, data):
    """REQ-FUNC-060: without a valid date range, nothing is deleted and the page names the problem (REQ-INT-005)."""
    client.force_login(admin)
    response = client.post(DELETE, {**data, "confirm": "yes"})
    assert response.status_code == 400
    assert "correct the dates" in response.content.decode()
    assert CheckRequest.objects.count() == 3


def test_empty_date_range_has_nothing_to_delete(client, admin, checks):
    """REQ-FUNC-060, REQ-INT-005: a range without checks says so and offers no delete button."""
    client.force_login(admin)
    page = client.post(DELETE, {"date_from": "2025-01-01", "date_to": "2025-12-31"}).content.decode()
    assert "nothing to delete" in page and 'name="confirm"' not in page


def test_check_arriving_between_the_two_clicks_is_not_deleted_unseen(client, admin, requester, organization, checks):
    """REQ-FUNC-060: a check stored after the confirmation page was shown makes the count differ; nothing is
    deleted and the page comes again with the new numbers, so the admin confirms what they actually saw."""
    client.force_login(admin)
    data = {"date_from": "2026-11-01", "date_to": "2026-11-30"}
    page = client.post(DELETE, data).content.decode()
    assert 'name="expected" value="3"' in page

    late = make_request(
        organization, requester, vat_number="ATU10000004", company_name="Delta Bau GmbH", received_at=day(17, 15)
    )
    response = client.post(DELETE, {**data, "expected": 3, "confirm": "yes"})

    assert response.status_code == 200
    page = response.content.decode()
    assert "The number of checks changed since you opened this page, so nothing was deleted." in page
    assert "You are about to delete 4 checks" in page and "Delta Bau GmbH" in page
    assert 'name="expected" value="4"' in page
    assert CheckRequest.objects.count() == 4
    assert not AuditEntry.objects.filter(action=Action.CHECKS_DELETED).exists()

    response = client.post(DELETE, {**data, "expected": 4, "confirm": "yes"}, follow=True)
    assert not CheckRequest.objects.exists() and not exists(late)
    assert response.content.decode().count("4 checks deleted.") == 1  # shown once, by base.html (SCRUM-75)


def test_confirm_without_or_with_a_wrong_expected_count_deletes_nothing(client, admin, checks):
    """REQ-FUNC-060: a confirmation must carry the count it showed; a missing or wrong one only shows the page again."""
    client.force_login(admin)
    for expected in (None, "abc", 1):
        data = {"ids": [checks[0].id, checks[1].id], "confirm": "yes"}
        if expected is not None:
            data["expected"] = expected
        response = client.post(DELETE, data)
        assert response.status_code == 200 and "You are about to delete 2 checks" in response.content.decode()
    assert CheckRequest.objects.count() == 3


def test_count_check_happens_inside_the_deleting_transaction(admin, checks):
    """REQ-FUNC-060: delete_check_requests() itself refuses when the count differs from the expected one."""
    from checks.deletion import CountChanged, delete_check_requests

    with pytest.raises(CountChanged):
        delete_check_requests(admin, CheckRequest.objects.filter(organization=admin.organization), expected=2)
    assert CheckRequest.objects.count() == 3
    assert not AuditEntry.objects.filter(action=Action.CHECKS_DELETED).exists()


# --- Web: who may delete ---


@pytest.mark.parametrize(
    "roles",
    [{"is_request_user": True}, {"is_review_user": True}, {"is_request_user": True, "is_review_user": True}],
    ids=["request-user", "review-user", "both"],
)
def test_only_org_admins_can_delete_on_the_web(client, organization, checks, roles):
    """REQ-FUNC-060, SRS Appendix A: other roles get 403 and see no delete controls."""
    user = make_user("someone@beispielbau.at", organization, **roles)
    client.force_login(user)
    assert client.post(DELETE, {"ids": [checks[0].id], "confirm": "yes"}).status_code == 403
    assert CheckRequest.objects.count() == 3
    assert "Delete" not in client.get(LIST).content.decode()


def test_super_admin_cannot_delete(client, checks):
    """REQ-FUNC-060, REQ-FUNC-063: the Super Admin has no organization and cannot delete check requests here."""
    from accounts.models import User

    superuser = User.objects.create_superuser(email="root@bizpartnercheck.at", password="StrongPassword123!")
    client.force_login(superuser)
    assert client.post(DELETE, {"ids": [checks[0].id], "confirm": "yes"}).status_code == 403
    assert CheckRequest.objects.count() == 3


def test_delete_needs_login_and_post(client, admin, checks):
    """REQ-FUNC-060: anonymous users are sent to log in; GET deletes nothing."""
    assert client.post(DELETE, {"ids": [checks[0].id], "confirm": "yes"}).status_code == 302
    client.force_login(admin)
    assert client.get(DELETE).status_code == 405
    assert CheckRequest.objects.count() == 3


def test_org_admin_sees_delete_controls(client, admin, checks):
    """REQ-FUNC-060: the list has a box per check and a date-range form; the detail page a delete button."""
    client.force_login(admin)
    page = client.get(LIST).content.decode()
    assert page.count('form="delete-selected"') == 3
    assert "Delete selected checks" in page and "Delete checks in this range" in page
    detail = client.get(reverse("check_detail", args=[checks[0].id])).content.decode()
    assert "Delete this check" in detail


# --- Audit ---


def test_deletion_leaves_one_content_free_audit_entry(client, admin, checks):
    """REQ-FUNC-061, REQ-COMP-002: one entry with who, when, how many and the date range; no VAT, name or result."""
    client.force_login(admin)
    client.post(DELETE, {"ids": [checks[0].id, checks[1].id], "expected": 2, "confirm": "yes"})

    entry = only_deletion_entry()
    assert (entry.organization, entry.actor_email, entry.target) == (admin.organization, admin.email, "")
    assert entry.details == {"count": 2, "from": "2026-11-03T09:00:00+00:00", "to": "2026-11-10T09:00:00+00:00"}
    text = json.dumps([e.target for e in AuditEntry.objects.all()] + [e.details for e in AuditEntry.objects.all()])
    for content in ("ATU10000001", "ATU10000002", "Alpha", "Beta", "TRUE", "FALSE", str(checks[0].id)):
        assert content not in text


def test_deleting_nothing_writes_no_audit_entry(admin):
    """REQ-FUNC-061: an empty deletion is no action and is not audited."""
    from checks.deletion import delete_check_requests

    assert delete_check_requests(admin, CheckRequest.objects.none()) == 0
    assert not AuditEntry.objects.filter(action=Action.CHECKS_DELETED).exists()


def test_failing_audit_write_keeps_the_checks(admin, checks, monkeypatch):
    """REQ-FUNC-061: deleting and auditing happen together; if the entry can't be written, nothing is deleted."""
    from checks import deletion

    def fail(*args, **kwargs):
        raise RuntimeError("database gone")

    monkeypatch.setattr(deletion.log, "record_checks_deleted", fail)
    with pytest.raises(RuntimeError):
        deletion.delete_check_requests(admin, CheckRequest.objects.filter(organization=admin.organization))
    assert CheckRequest.objects.count() == 3


# --- API: DELETE /api/v1/checks/{id} ---


def test_api_delete_removes_the_check_completely(client, admin, checks):
    """REQ-FUNC-060, REQ-COMP-002: DELETE answers 204; afterwards GET answers 404 and the rows are gone."""
    _, value = ApiToken.issue(admin, "ERP", created_by=admin)
    target = checks[0]

    response = client.delete(api_url(target), **bearer(value))

    assert response.status_code == 204 and response.content == b""
    assert not exists(target) and not CheckRequestResult.objects.filter(request_id=target.id).exists()
    assert client.get(api_url(target), **bearer(value)).status_code == 404
    assert client.delete(api_url(target), **bearer(value)).status_code == 404  # already gone
    entry = only_deletion_entry()
    assert entry.details["count"] == 1 and entry.actor_email == admin.email


def test_api_delete_of_another_organizations_check_is_404(client, admin, foreign_check):
    """REQ-FUNC-060, REQ-FUNC-013: another organization's check answers 404 and stays."""
    _, value = ApiToken.issue(admin, "ERP", created_by=admin)
    response = client.delete(api_url(foreign_check), **bearer(value))
    assert response.status_code == 404 and response.json()["error"]["code"] == "NOT_FOUND"
    assert exists(foreign_check)


def test_api_delete_needs_the_org_admin_role(client, requester, checks):
    """REQ-FUNC-060, SRS Appendix A: a Request User gets 403, even for their own check."""
    _, value = ApiToken.issue(requester, "ERP", created_by=requester)
    response = client.delete(api_url(checks[0]), **bearer(value))
    assert response.status_code == 403 and response.json()["error"]["code"] == "PERMISSION_DENIED"
    assert exists(checks[0])


def test_api_delete_needs_authentication(client, checks):
    """REQ-FUNC-060, REQ-INT-011: without login the call answers 401 and deletes nothing."""
    assert client.delete(api_url(checks[0])).status_code == 401
    assert exists(checks[0])


def test_api_delete_with_session_needs_csrf_token(admin, checks):
    """REQ-FUNC-060: a session call without the CSRF token is refused, so no other site can delete checks."""
    from django.test import Client

    client = Client(enforce_csrf_checks=True)
    client.force_login(admin)
    response = client.delete(api_url(checks[0]))
    assert response.status_code == 403 and response.json()["error"]["code"] == "CSRF_FAILED"
    assert exists(checks[0])


# --- Stored results stay immutable ---


def test_updates_stay_blocked_only_deleting_works(checks):
    """REQ-FUNC-051: save(), update() and bulk_update() still refuse; deleting the whole request is the only way."""
    check_request = checks[0]
    check_request.company_name = "Changed"
    with pytest.raises(ValueError):
        check_request.save()
    with pytest.raises(ValueError):
        CheckRequest.objects.filter(pk=check_request.pk).update(company_name="Changed")
    with pytest.raises(ValueError):
        check_request.results.update(result="FALSE")

    check_request.delete()
    assert not exists(check_request)


def test_api_put_and_patch_are_still_refused(client, admin, checks):
    """REQ-FUNC-051: the API offers no way to change a stored check; PUT and PATCH answer 405."""
    _, value = ApiToken.issue(admin, "ERP", created_by=admin)
    for method in (client.put, client.patch):
        response = method(api_url(checks[0]), "{}", content_type="application/json", **bearer(value))
        assert response.status_code == 405 and response["Allow"] == "GET, DELETE"
