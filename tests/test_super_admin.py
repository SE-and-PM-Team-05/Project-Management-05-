"""The Super Admin's screens on /admin/: organizations, the sync log and a manual sync (SCRUM-35).

The Super Admin manages organizations without ever seeing what their check requests contain.
"""

from datetime import UTC, datetime, timedelta
from unittest import mock

import pytest
from django.contrib import admin
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from accounts.api_auth import authenticate_token
from accounts.models import ApiToken, Invitation, Organization, User
from checks.models import CheckRequest, CheckRequestResult, FakeCompany, SyncLog
from checks.sync import sync_bmf
from tests.bmf_samples import SAMPLE
from tests.test_login import CLAIMS, EMAIL, is_logged_in, keycloak_login

PARTNER_VAT = "ATU12345678"
PARTNER_NAME = "Geheim Bau GmbH"


def make_org(name="Muster Bau GmbH"):
    return Organization.objects.create(
        name=name, address="Hauptstraße 1, 3500 Krems", vat_number="ATU99999999", terms_accepted_at=timezone.now()
    )


def make_check(organization, user):
    received_at = datetime(2026, 11, 20, 9, 0, tzinfo=UTC)
    check_request = CheckRequest.objects.create(
        organization=organization,
        requested_by=user,
        requested_by_name=user.email,
        channel=CheckRequest.CHANNEL_WEB,
        vat_number=PARTNER_VAT,
        company_name=PARTNER_NAME,
        received_at=received_at,
        completed_at=received_at + timedelta(seconds=3),
    )
    CheckRequestResult.objects.create(
        request=check_request, position=0, check_name="vatValid", result="TRUE", source="VIES"
    )
    return check_request


@pytest.fixture
def org(db):
    return make_org()


@pytest.fixture
def member(org):
    return User.objects.create_user(EMAIL, organization=org, is_org_admin=True, is_request_user=True)


@pytest.fixture
def super_admin(db):
    return User.objects.create_superuser("admin@bizpartnercheck.at", "Sicheres-Passwort-42")


@pytest.fixture
def admin_client(super_admin):
    client = Client()
    client.force_login(super_admin, backend="accounts.backends.LockoutBackend")
    return client


def deactivate(admin_client, *organizations):
    return admin_client.post(
        reverse("admin:accounts_organization_changelist"),
        {"action": "deactivate", "_selected_action": [o.pk for o in organizations]},
    )


# Organizations


def test_super_admin_creates_an_organization(admin_client):
    """REQ-FUNC-014: the Super Admin creates an organization; it starts active."""
    response = admin_client.post(
        reverse("admin:accounts_organization_add"),
        {
            "name": "Neu Bau GmbH",
            "address": "Ringstraße 2, 1010 Wien",
            "vat_number": "ATU11111111",
            "terms_accepted_at_0": "2026-12-04",
            "terms_accepted_at_1": "10:00:00",
            "is_active": "on",
        },
    )
    assert response.status_code == 302
    assert Organization.objects.get(name="Neu Bau GmbH").is_active


def test_list_shows_name_registration_date_and_number_of_checks(admin_client, org, member):
    """REQ-FUNC-014: the list shows name, registration date and number of checks, but no check content
    (REQ-FUNC-063)."""
    make_check(org, member)
    make_check(org, member)
    make_org("Leer Bau GmbH")

    response = admin_client.get(reverse("admin:accounts_organization_changelist"))
    assert response.status_code == 200
    rows = {row.name: row.number_of_checks for row in response.context["cl"].result_list}
    assert rows == {"Muster Bau GmbH": 2, "Leer Bau GmbH": 0}
    page = response.content.decode()
    assert "Registered" in page and "Number of checks" in page
    assert PARTNER_VAT not in page and PARTNER_NAME not in page


def test_deactivated_org_rejects_its_users_at_login(admin_client, org, member):
    """REQ-FUNC-014: users of a deactivated organization can't log in."""
    deactivate(admin_client, org)
    org.refresh_from_db()
    assert not org.is_active

    client = Client()
    keycloak_login(client, CLAIMS)
    assert not is_logged_in(client)


def test_deactivating_an_org_ends_open_sessions(admin_client, org, member):
    """REQ-FUNC-014: a member who is logged in is logged out on the next request after deactivation."""
    client = Client()
    keycloak_login(client, CLAIMS)
    assert is_logged_in(client)

    deactivate(admin_client, org)
    assert not is_logged_in(client)


def test_deactivated_org_rejects_its_tokens_and_reactivation_restores_them(admin_client, org, member):
    """REQ-FUNC-014: tokens of a deactivated organization are rejected; reactivating makes them work again."""
    _, value = ApiToken.issue(member, "ERP", created_by=member)
    assert authenticate_token(value) is not None

    deactivate(admin_client, org)
    assert authenticate_token(value) is None
    response = Client().get(reverse("api_create_check"), headers={"Authorization": f"Bearer {value}"})
    assert response.status_code == 401

    admin_client.post(
        reverse("admin:accounts_organization_changelist"), {"action": "reactivate", "_selected_action": [org.pk]}
    )
    assert authenticate_token(value) is not None
    client = Client()
    keycloak_login(client, CLAIMS)
    assert is_logged_in(client)


def test_deactivating_one_org_leaves_others_alone(admin_client, org, member):
    """REQ-FUNC-014: only the selected organization is deactivated."""
    other = make_org("Anders Bau GmbH")
    other_member = User.objects.create_user("bob@anders.at", organization=other, is_request_user=True)
    _, value = ApiToken.issue(other_member, "ERP", created_by=other_member)

    deactivate(admin_client, org)
    assert authenticate_token(value) is not None


def test_super_admin_still_logs_in_with_no_organization(admin_client):
    """REQ-FUNC-014: the Super Admin has no organization, so deactivating organizations never locks them out."""
    assert admin_client.get(reverse("admin:index")).status_code == 200


def test_delete_page_shows_counts_but_no_check_content(admin_client, org, member):
    """REQ-FUNC-063, REQ-FUNC-014: the delete confirmation lists what goes, as counts, never check content."""
    make_check(org, member)
    response = admin_client.get(reverse("admin:accounts_organization_delete", args=[org.pk]))
    assert response.status_code == 200
    page = response.content.decode()
    assert "Muster Bau GmbH" in page
    assert "Check requests: 1" in page
    assert PARTNER_VAT not in page and PARTNER_NAME not in page


def test_bulk_delete_page_shows_no_check_content(admin_client, org, member):
    """REQ-FUNC-063: the "delete selected" confirmation shows no check content either."""
    make_check(org, member)
    response = admin_client.post(
        reverse("admin:accounts_organization_changelist"), {"action": "delete_selected", "_selected_action": [org.pk]}
    )
    page = response.content.decode()
    assert "Check requests: 1" in page
    assert PARTNER_VAT not in page and PARTNER_NAME not in page


def test_deleting_an_org_removes_all_its_data(admin_client, org, member):
    """REQ-FUNC-014: after deletion no record of the organization remains."""
    other = make_org("Anders Bau GmbH")
    other_member = User.objects.create_user("bob@anders.at", organization=other, is_request_user=True)
    make_check(other, other_member)
    make_check(org, member)
    ApiToken.issue(member, "ERP", created_by=member)
    Invitation.objects.create(organization=org, email="neu@musterbau.at", token_hash="x" * 64)

    response = admin_client.post(reverse("admin:accounts_organization_delete", args=[org.pk]), {"post": "yes"})
    assert response.status_code == 302

    assert not Organization.objects.filter(pk=org.pk).exists()
    assert not User.objects.filter(email=EMAIL).exists()
    assert not ApiToken.objects.filter(user__email=EMAIL).exists()
    assert not Invitation.objects.exists()
    assert list(CheckRequest.objects.values_list("organization__name", flat=True)) == ["Anders Bau GmbH"]
    assert CheckRequestResult.objects.count() == 1


def test_member_cannot_open_the_admin(org, member):
    """REQ-FUNC-014: only the Super Admin manages organizations."""
    client = Client()
    keycloak_login(client, CLAIMS)
    response = client.get(reverse("admin:accounts_organization_changelist"))
    assert response.status_code == 302
    assert response.url.startswith(reverse("admin:login"))


# Check request content


def test_no_admin_screen_for_check_requests():
    """REQ-FUNC-063: there is no admin screen for check requests or their results."""
    assert not admin.site.is_registered(CheckRequest)
    assert not admin.site.is_registered(CheckRequestResult)


def test_no_admin_page_shows_check_content(admin_client, org, member):
    """REQ-FUNC-063: none of the Super Admin's list and edit pages shows a check request's content."""
    make_check(org, member)
    pages = [reverse("admin:index")]
    for model in admin.site._registry:
        info = (model._meta.app_label, model._meta.model_name)
        pages.append(reverse(f"admin:{info[0]}_{info[1]}_changelist"))
    pages.append(reverse("admin:accounts_organization_change", args=[org.pk]))
    pages.append(reverse("admin:accounts_user_change", args=[member.pk]))
    for page in pages:
        response = admin_client.get(page)
        assert response.status_code == 200, page
        content = response.content.decode()
        assert PARTNER_VAT not in content and PARTNER_NAME not in content, page


# Sync log and manual sync


def test_sync_log_page_has_a_start_button(admin_client):
    """REQ-FUNC-074: the Super Admin sees the sync log with a button to start a sync."""
    response = admin_client.get(reverse("admin:checks_synclog_changelist"))
    assert response.status_code == 200
    assert reverse("admin:checks_synclog_start_sync") in response.content.decode()


def test_manual_sync_creates_a_log_row(admin_client):
    """REQ-FUNC-074: starting a sync manually creates a log row."""
    with mock.patch("checks.admin.sync_bmf", lambda: sync_bmf(download=lambda: SAMPLE)):
        response = admin_client.post(reverse("admin:checks_synclog_start_sync"), follow=True)
    log = SyncLog.objects.get()
    assert log.outcome == SyncLog.OUTCOME_SUCCESS
    assert FakeCompany.objects.count() == log.number_of_entries
    assert "BMF sync finished" in response.content.decode()


def test_failed_manual_sync_creates_a_failed_row(admin_client):
    """REQ-FUNC-074: a manual sync that fails still creates a log row and shows the error."""
    with mock.patch("checks.admin.sync_bmf", lambda: sync_bmf(download=mock.Mock(side_effect=OSError("down")))):
        response = admin_client.post(reverse("admin:checks_synclog_start_sync"), follow=True)
    assert SyncLog.objects.get().outcome == SyncLog.OUTCOME_FAILED
    assert "BMF sync failed" in response.content.decode()


def test_manual_sync_needs_post(admin_client):
    """REQ-FUNC-074: a sync is only started by the button (POST), never by opening a link."""
    assert admin_client.get(reverse("admin:checks_synclog_start_sync")).status_code == 405
    assert not SyncLog.objects.exists()


def test_staff_without_superuser_cannot_start_a_sync(db):
    """REQ-FUNC-074: only the Super Admin starts a sync."""
    staff = User.objects.create_user("staff@bizpartnercheck.at", "pw", is_staff=True)
    client = Client()
    client.force_login(staff, backend="accounts.backends.LockoutBackend")
    assert client.post(reverse("admin:checks_synclog_start_sync")).status_code == 403
    assert not SyncLog.objects.exists()
