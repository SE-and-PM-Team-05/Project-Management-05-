"""SCRUM-34: the audit log – who did what in an organization.

REQ-FUNC-061 (one entry per audited action), REQ-FUNC-062 (the Org Admin views and filters only their own
organization's log), REQ-SEC-007 (no passwords, tokens or check content; only Org Admins read it), REQ-FUNC-013.
"""

import json
import re
from datetime import UTC, datetime

import pytest
from django.contrib.auth import authenticate
from django.core import mail
from django.test import RequestFactory
from django.urls import reverse
from django.utils import timezone

from accounts.models import ApiToken, Invitation, Organization, User
from audit import log
from audit.models import AuditEntry
from tests.test_checks_api import hfu, registers, vies  # noqa: F401 – the sources stay mocked
from tests.test_login import CLAIMS, keycloak_login

Action = AuditEntry.Action
AUDIT = reverse("audit_log")
PASSWORD = "Sicheres-Passwort-42"


def make_org(name="Beispiel Bau GmbH"):
    return Organization.objects.create(
        name=name, address="Hauptstraße 1, 3500 Krems", vat_number="ATU99999999", is_verified=True,
        terms_accepted_at=timezone.now(),
    )  # fmt: skip


def make_user(email, organization, **roles):
    return User.objects.create_user(
        email=email, password=PASSWORD, first_name="Anna", last_name="Beispiel", organization=organization, **roles
    )


@pytest.fixture
def org(db):
    return make_org()


@pytest.fixture
def other_org(db):
    return make_org("Andere Bau GmbH")


@pytest.fixture
def admin(org):
    return make_user("admin@beispielbau.at", org, is_org_admin=True, is_review_user=True)


@pytest.fixture
def anna(org):
    return make_user("anna@beispielbau.at", org, is_request_user=True)


def entries(action, **filters):
    return list(AuditEntry.objects.filter(action=action, **filters))


def only_entry(action, **filters):
    found = entries(action, **filters)
    assert len(found) == 1, found
    return found[0]


def all_entries_as_text():
    return json.dumps(
        [[e.actor_email, e.action, e.target, e.details] for e in AuditEntry.objects.all()], ensure_ascii=False
    )


# --- Logins ---


def test_keycloak_login_is_audited(client, db):
    """REQ-FUNC-061: a successful Keycloak login creates exactly one entry in the user's organization."""
    org = make_org()
    user = make_user(CLAIMS["email"], org, is_review_user=True)
    keycloak_login(client)
    entry = only_entry(Action.LOGIN_SUCCEEDED)
    assert (entry.organization, entry.actor_email, entry.details) == (org, user.email, {"method": "keycloak"})
    assert entry.created_at <= timezone.now()


def test_keycloak_login_of_deactivated_member_is_audited_as_failed(client, db):
    """REQ-FUNC-061: a refused Keycloak login creates exactly one failed entry, which the Org Admin can see."""
    org = make_org()
    user = make_user(CLAIMS["email"], org, is_review_user=True)
    user.is_active = False
    user.save()
    keycloak_login(client)
    assert entries(Action.LOGIN_SUCCEEDED) == []
    entry = only_entry(Action.LOGIN_FAILED)
    assert (entry.organization, entry.actor_email) == (org, user.email)
    assert entry.details == {"method": "keycloak", "reason": "inactive"}


def test_keycloak_login_of_deactivated_organization_is_audited_as_failed(client, db):
    """REQ-FUNC-061: a member of a deactivated organization is refused, and the attempt is audited once."""
    org = make_org()
    make_user(CLAIMS["email"], org, is_review_user=True)
    Organization.objects.filter(pk=org.pk).update(is_active=False)
    keycloak_login(client)
    assert only_entry(Action.LOGIN_FAILED).organization == org


def test_failed_keycloak_login_without_account_belongs_to_no_organization(client, db):
    """REQ-FUNC-061, REQ-FUNC-062: a failure Keycloak can't tie to an account is audited but shown to no Org Admin."""
    keycloak_login(client, claims={**CLAIMS, "email_verified": False})
    entry = only_entry(Action.LOGIN_FAILED)
    assert (entry.organization, entry.actor_email) == (None, "")


def test_admin_password_login_is_audited(client, db):
    """REQ-FUNC-061: the Super Admin's password login is audited, outside every organization."""
    User.objects.create_superuser("root@bizpartnercheck.at", PASSWORD)
    client.post(reverse("admin:login"), {"username": "root@bizpartnercheck.at", "password": PASSWORD})
    entry = only_entry(Action.LOGIN_SUCCEEDED)
    assert (entry.organization, entry.details) == (None, {"method": "password"})


def test_failed_password_login_is_audited_without_the_password(client, anna):
    """REQ-FUNC-061, REQ-SEC-007: a wrong password gives one failed entry naming the account, never the password."""
    client.post(reverse("admin:login"), {"username": "ANNA@beispielbau.at", "password": "falsches-Passwort-7"})
    entry = only_entry(Action.LOGIN_FAILED)
    assert (entry.organization, entry.details) == (anna.organization, {"method": "password"})
    assert "falsches-Passwort-7" not in all_entries_as_text()
    assert "*****" not in all_entries_as_text()


def test_failed_login_with_unknown_email_belongs_to_no_organization(db):
    """REQ-FUNC-061: an unknown email address is audited, but in no organization's log."""
    request = RequestFactory().post("/admin/login/")
    assert authenticate(request, username="nobody@example.com", password="x") is None
    assert only_entry(Action.LOGIN_FAILED).organization is None


# --- Users and roles ---


def test_registering_an_organization_is_audited(client, db, vies):  # noqa: F811
    """REQ-FUNC-061: registering an organization gives its first user all roles, audited once."""
    from tests.test_checks_api import vies_answer

    vies.return_value = vies_answer()
    user = User.objects.create_user("lea@musterbau.at")
    client.force_login(user)
    data = {"organization_name": "Muster Bau GmbH", "address": "Hauptstraße 1", "vat_number": "ATU12345678"}
    client.post(reverse("register"), {**data, "accept_terms": "on"})
    user.refresh_from_db()
    entry = only_entry(Action.ORGANIZATION_REGISTERED)
    assert (entry.organization_id, entry.actor_email) == (user.organization_id, user.email)
    assert entry.details == {"roles": ["Org Admin", "Request User", "Review User"]}


def test_invitation_and_joining_are_audited(client, admin):
    """REQ-FUNC-061: sending an invitation and accepting it are one entry each."""
    client.force_login(admin)
    client.post(reverse("invite_member"), {"email": "ben@beispielbau.at", "is_review_user": "on"})
    sent = only_entry(Action.INVITATION_SENT)
    assert (sent.organization, sent.actor_email, sent.target) == (admin.organization, admin.email, "ben@beispielbau.at")
    assert sent.details == {"roles": ["Review User"]}

    path = re.search(r"http://testserver(/team/accept/[^ \n]+)", mail.outbox[-1].body).group(1)
    ben = User.objects.create_user("ben@beispielbau.at")
    client.force_login(ben)
    client.post(path)
    joined = only_entry(Action.MEMBER_JOINED)
    assert (joined.organization, joined.actor_email, joined.details) == (
        admin.organization, ben.email, {"roles": ["Review User"]}
    )  # fmt: skip
    assert Invitation.objects.get().accepted_at is not None
    # The invitation link is a secret too (REQ-SEC-007).
    assert path.rsplit("/", 2)[-2] not in all_entries_as_text()


def test_role_change_is_audited_with_roles_before_and_after(client, admin, anna):
    """REQ-FUNC-061: changing a member's roles is one entry with the roles before and after."""
    client.force_login(admin)
    data = {"first_name": "Anna", "last_name": "Beispiel", "is_request_user": "on", "is_review_user": "on"}
    client.post(reverse("edit_member", args=[anna.pk]), data)
    entry = only_entry(Action.MEMBER_CHANGED)
    assert (entry.actor_email, entry.target) == (admin.email, anna.email)
    assert entry.details == {"rolesBefore": ["Request User"], "rolesAfter": ["Request User", "Review User"]}


def test_name_change_is_audited_without_the_name(client, admin, anna):
    """REQ-FUNC-061, REQ-SEC-007: a name change is audited as such; the names are not stored."""
    client.force_login(admin)
    data = {"first_name": "Annemarie", "last_name": "Beispiel", "is_request_user": "on"}
    client.post(reverse("edit_member", args=[anna.pk]), data)
    assert only_entry(Action.MEMBER_CHANGED).details == {"nameChanged": True}
    assert "Annemarie" not in all_entries_as_text()


def test_saving_a_member_unchanged_is_not_audited(client, admin, anna):
    """REQ-FUNC-061: only real changes are audited."""
    client.force_login(admin)
    data = {"first_name": "Anna", "last_name": "Beispiel", "is_request_user": "on"}
    client.post(reverse("edit_member", args=[anna.pk]), data)
    assert entries(Action.MEMBER_CHANGED) == []


def test_deactivating_reactivating_and_deleting_a_member_are_audited(client, admin, anna):
    """REQ-FUNC-061: each of the three actions is one entry naming the member."""
    client.force_login(admin)
    client.post(reverse("deactivate_member", args=[anna.pk]))
    client.post(reverse("deactivate_member", args=[anna.pk]))  # already deactivated: nothing happens
    client.post(reverse("reactivate_member", args=[anna.pk]))
    client.post(reverse("delete_member", args=[anna.pk]))
    for action in (Action.MEMBER_DEACTIVATED, Action.MEMBER_REACTIVATED, Action.MEMBER_DELETED):
        entry = only_entry(action)
        assert (entry.organization, entry.actor_email, entry.target) == (admin.organization, admin.email, anna.email)
    # The entries outlive the deleted member and still name who acted on whom.
    assert not User.objects.filter(pk=anna.pk).exists()


def test_role_change_by_the_super_admin_is_audited(client, anna):
    """REQ-FUNC-061: a change on the admin site shows up in the member's organization's log."""
    root = User.objects.create_superuser("root@bizpartnercheck.at", PASSWORD)
    client.force_login(root)
    url = reverse("admin:accounts_user_change", args=[anna.pk])
    form = client.get(url).context["adminform"].form
    data = {key: value for key, value in form.initial.items() if value is not None and key != "password"}
    data.update(
        {"organization": anna.organization_id, "is_active": "on", "is_review_user": "on", "groups": [],
         "user_permissions": [], "last_login_0": "", "last_login_1": "", "date_joined_0": "2026-12-01",
         "date_joined_1": "10:00:00"}
    )  # fmt: skip
    data.pop("is_request_user")
    for flag in ("is_staff", "is_superuser", "is_org_admin", "must_change_password"):
        data.pop(flag, None)
    assert client.post(url, data).status_code == 302
    entry = only_entry(Action.MEMBER_CHANGED)
    assert (entry.organization, entry.actor_email) == (anna.organization, root.email)
    assert entry.details["rolesAfter"] == ["Review User"]


# --- API tokens ---


def test_token_created_and_revoked_on_the_web_page_are_audited(client, admin, anna):
    """REQ-FUNC-061, REQ-SEC-007: creating and revoking a token are one entry each, without the token value."""
    client.force_login(admin)
    response = client.post(reverse("api_tokens"), {"name": "ERP", "owner": anna.pk, "expires_on": ""})
    value = response.context["new_value"]
    token = ApiToken.objects.get()
    created = only_entry(Action.TOKEN_CREATED)
    assert (created.organization, created.actor_email, created.target) == (
        admin.organization, admin.email, f"ERP ({token.prefix}…)"
    )  # fmt: skip
    assert created.details == {"owner": anna.email}

    client.post(reverse("revoke_api_token", args=[token.pk]))
    client.post(reverse("revoke_api_token", args=[token.pk]))  # already revoked: no second entry
    assert only_entry(Action.TOKEN_REVOKED).target == created.target
    assert value not in all_entries_as_text()
    assert token.token_hash not in all_entries_as_text()


def test_token_created_and_revoked_through_the_api_are_audited(client, anna):
    """REQ-FUNC-061, REQ-SEC-007: the same through /api/v1/tokens."""
    client.force_login(anna)
    response = client.post("/api/v1/tokens", {"name": "ERP"}, content_type="application/json")
    value = response.json()["token"]
    assert only_entry(Action.TOKEN_CREATED).actor_email == anna.email
    client.delete(f"/api/v1/tokens/{response.json()['id']}")
    assert only_entry(Action.TOKEN_REVOKED).organization == anna.organization
    assert value not in all_entries_as_text()


# --- API requests ---


def bearer(value):
    return {"HTTP_AUTHORIZATION": f"Bearer {value}"}


def test_every_api_request_is_audited_once(client, anna):
    """REQ-FUNC-061: an API call with a token creates exactly one entry with method, path, status and token."""
    token, value = ApiToken.issue(anna, "ERP", created_by=anna)
    assert client.get("/api/v1/checks", **bearer(value)).status_code == 200
    entry = only_entry(Action.API_REQUEST)
    assert (entry.organization, entry.actor_email) == (anna.organization, anna.email)
    assert entry.target == f"ERP ({token.prefix}…)"
    assert entry.details == {"method": "GET", "path": "/api/v1/checks", "status": 200, "auth": "token"}


def test_check_request_through_the_api_is_audited_without_its_content(client, anna):
    """REQ-FUNC-061, REQ-SEC-007: a started check is audited with its status; no VAT number, name or token value."""
    _, value = ApiToken.issue(anna, "ERP", created_by=anna)
    data = {"vatNumber": "ATU12345678", "companyName": "Muster Bau GmbH"}
    response = client.post("/api/v1/checks", data, content_type="application/json", **bearer(value))
    assert response.status_code == 200
    entry = only_entry(Action.API_REQUEST)
    assert entry.details == {"method": "POST", "path": "/api/v1/checks", "status": 200, "auth": "token"}
    text = all_entries_as_text()
    for secret in (value, "ATU12345678", "U12345678", "Muster Bau", "MUSTER BAU"):
        assert secret not in text


def test_query_string_is_not_audited(client, admin):
    """REQ-SEC-007: filters in the query string (VAT numbers, names) stay out of the audit log."""
    client.force_login(admin)
    client.get("/api/v1/checks?vatNumber=ATU12345678&companyName=Muster")
    entry = only_entry(Action.API_REQUEST)
    assert entry.details == {"method": "GET", "path": "/api/v1/checks", "status": 200, "auth": "session"}
    assert "ATU12345678" not in all_entries_as_text()


@pytest.mark.parametrize(
    "headers, status",
    [({}, 401), (bearer("bpc_unknown"), 401), ({"HTTP_AUTHORIZATION": "Basic abc"}, 401)],
    ids=["no-login", "unknown-token", "other-scheme"],
)
def test_rejected_api_request_without_account_is_audited_in_no_organization(client, db, headers, status):
    """REQ-FUNC-061: a rejected call is audited too; with no matching account it belongs to no organization."""
    response = client.post("/api/v1/checks", {}, content_type="application/json", **headers)
    assert response.status_code == status
    entry = only_entry(Action.API_REQUEST)
    assert (entry.organization, entry.actor_email, entry.details["status"]) == (None, "", status)
    assert "bpc_unknown" not in all_entries_as_text()


def test_call_with_revoked_token_is_audited_in_the_owners_organization(client, anna):
    """REQ-FUNC-061: a rejected call with a revoked token shows up in the token owner's organization."""
    token, value = ApiToken.issue(anna, "Old ERP", created_by=anna)
    token.revoke()
    assert client.get("/api/v1/checks", **bearer(value)).status_code == 401
    entry = only_entry(Action.API_REQUEST)
    assert (entry.organization, entry.actor_email) == (anna.organization, anna.email)
    assert entry.target == f"Old ERP ({token.prefix}…)"
    assert entry.details["status"] == 401


def test_web_pages_are_not_audited_as_api_requests(client, admin):
    """REQ-FUNC-061: only calls under /api/ are API requests."""
    client.force_login(admin)
    client.get(reverse("check_list"))
    client.get(AUDIT)
    assert entries(Action.API_REQUEST) == []


def test_failing_audit_write_does_not_change_the_answer(client, admin, monkeypatch):
    """REQ-FUNC-061: if the entry can't be written, the API still answers as it would have."""

    def broken(*args, **kwargs):
        raise RuntimeError("database gone")

    monkeypatch.setattr(log, "record_api_request", broken)
    client.force_login(admin)
    assert client.get("/api/v1/tokens").status_code == 200


# --- Deletions ---


def test_deleted_checks_are_audited_with_count_and_dates_only(client, admin):
    """REQ-FUNC-061: a deletion is audited with how many checks and their date range, nothing else."""
    start, end = datetime(2026, 1, 5, 8, tzinfo=UTC), datetime(2026, 3, 1, 17, tzinfo=UTC)
    entry = log.record_checks_deleted(admin, admin.organization, 12, start, end)
    assert entry.details == {"count": 12, "from": "2026-01-05T08:00:00+00:00", "to": "2026-03-01T17:00:00+00:00"}
    assert entry.target == ""
    client.force_login(admin)
    assert "Deleted 12 checks received from 2026-01-05 to 2026-03-01" in client.get(AUDIT).content.decode()


# --- Entries never change ---


def test_audit_entries_cannot_be_changed(admin):
    """REQ-FUNC-061: an entry is evidence; save() and update() refuse to change it."""
    entry = log.record_login(admin, "keycloak")
    entry.actor_email = "someone@else.at"
    with pytest.raises(ValueError):
        entry.save()
    with pytest.raises(ValueError):
        AuditEntry.objects.filter(pk=entry.pk).update(actor_email="someone@else.at")


# --- The audit log page ---


@pytest.mark.parametrize(
    "roles",
    [{"is_request_user": True}, {"is_review_user": True}, {"is_request_user": True, "is_review_user": True}],
    ids=["request-user", "review-user", "both"],
)
def test_only_org_admins_see_the_audit_log(client, org, roles):
    """REQ-FUNC-062, REQ-SEC-007: Request and Review Users can't read the audit log (SRS Appendix A)."""
    client.force_login(make_user("ben@beispielbau.at", org, **roles))
    assert client.get(AUDIT).status_code == 403


def test_super_admin_does_not_see_audit_logs(client, db):
    """REQ-FUNC-062, REQ-SEC-007: the Super Admin has no organization and no audit log page (SRS Appendix A)."""
    client.force_login(User.objects.create_superuser("root@bizpartnercheck.at", PASSWORD))
    assert client.get(AUDIT).status_code == 403


def test_audit_log_needs_login(client, db):
    """REQ-SEC-007: an anonymous visitor is sent to the login."""
    assert client.get(AUDIT).status_code == 302


def test_org_admin_sees_only_their_organizations_entries(client, admin, other_org):
    """REQ-FUNC-062, REQ-FUNC-013: entries of other organizations and of no organization are never shown."""
    stranger = make_user("eve@anderebau.at", other_org, is_org_admin=True)
    log.record_member_deleted(stranger, make_user("x@anderebau.at", other_org))
    log.record_failed_login("ghost@example.com", "password")
    log.record_member_deleted(admin, make_user("old@beispielbau.at", admin.organization))
    client.force_login(admin)
    page = client.get(AUDIT)
    html = page.content.decode()
    assert "Deleted old@beispielbau.at" in html
    assert "anderebau" not in html
    assert "ghost@example.com" not in html
    assert {entry.organization_id for entry in page.context["page"]} == {admin.organization_id}


HISTORY = [
    (datetime(2026, 12, 1, 9, tzinfo=UTC), Action.LOGIN_SUCCEEDED, "anna@beispielbau.at", ""),
    (datetime(2026, 12, 2, 23, 59, tzinfo=UTC), Action.MEMBER_DELETED, "admin@beispielbau.at", "anna@beispielbau.at"),
    (datetime(2026, 12, 3, 0, 1, tzinfo=UTC), Action.LOGIN_SUCCEEDED, "admin@beispielbau.at", ""),
]


@pytest.fixture
def history(admin):
    """Three entries on different UTC days, by two users."""
    for moment, action, actor, target in HISTORY:
        details = {"roles": ["Request User"]} if action == Action.MEMBER_DELETED else {"method": "keycloak"}
        AuditEntry.objects.create(
            created_at=moment, organization=admin.organization, actor_email=actor, action=action, target=target,
            details=details,
        )  # fmt: skip


def listed(client, admin, **filters):
    """The (action, user) rows the audit log page shows for these filters, without the test's own login entry."""
    client.force_login(admin)
    AuditEntry.objects.filter(created_at__gt=datetime(2026, 12, 4, tzinfo=UTC)).delete()
    response = client.get(AUDIT, filters)
    page = response.context["page"]
    return response, [] if page is None else [(e.action, e.actor_email) for e in page]


def test_audit_log_lists_newest_first(client, admin, history):
    """REQ-FUNC-062: newest entry on top, with who and what."""
    response, rows = listed(client, admin)
    assert rows == [
        (Action.LOGIN_SUCCEEDED, admin.email),
        (Action.MEMBER_DELETED, admin.email),
        (Action.LOGIN_SUCCEEDED, "anna@beispielbau.at"),
    ]
    html = response.content.decode()
    assert "2026-12-02 23:59:00" in html
    assert "Deleted anna@beispielbau.at" in html


@pytest.mark.parametrize(
    "filters, expected",
    [
        (
            {"action": "login_succeeded"},
            [(Action.LOGIN_SUCCEEDED, "admin@beispielbau.at"), (Action.LOGIN_SUCCEEDED, "anna@beispielbau.at")],
        ),
        ({"user": "ANNA"}, [(Action.LOGIN_SUCCEEDED, "anna@beispielbau.at")]),
        ({"text": "anna@"}, [(Action.MEMBER_DELETED, "admin@beispielbau.at")]),
        ({"date_from": "2026-12-02", "date_to": "2026-12-02"}, [(Action.MEMBER_DELETED, "admin@beispielbau.at")]),
        ({"date_to": "2026-12-01"}, [(Action.LOGIN_SUCCEEDED, "anna@beispielbau.at")]),
    ],
    ids=["action", "user", "concerns", "one-day", "until"],
)
def test_audit_log_filters(client, admin, history, filters, expected):
    """REQ-FUNC-062: filter by action, acting user, what it concerns and UTC date range (both days inclusive)."""
    assert listed(client, admin, **filters)[1] == expected


def test_audit_log_rejects_reversed_date_range(client, admin, history):
    """REQ-FUNC-062: an end before the start is a form error, not an empty list."""
    response, rows = listed(client, admin, date_from="2026-12-03", date_to="2026-12-01")
    assert rows == []
    assert response.context["form"].errors["date_to"]


def test_audit_log_pages_by_50(client, admin):
    """REQ-FUNC-062: 50 entries per page."""
    for _ in range(55):
        log.record_failed_login(admin.email, "password", user=admin)
    client.force_login(admin)
    first = client.get(AUDIT).context["page"]
    assert (len(first), first.paginator.count) == (50, 56)  # 55 failures and this login


def test_audit_log_page_is_german_for_german_users(client, admin):
    """REQ-INT-001, REQ-FUNC-062: page and entry texts are translated; codes and role names stay as they are."""
    log.record_invitation_sent(admin, Invitation(organization=admin.organization, email="neu@beispielbau.at",
                                                 is_review_user=True))  # fmt: skip
    client.force_login(admin)
    html = client.get(AUDIT, HTTP_ACCEPT_LANGUAGE="de").content.decode()
    assert "Audit-Protokoll" in html
    assert "neu@beispielbau.at als Review User eingeladen" in html
