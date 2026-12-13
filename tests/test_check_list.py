"""The list of stored check requests with filters, sorting and paging (SCRUM-89)."""

from datetime import UTC, datetime, timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from accounts.models import Organization, User
from checks.listing import PAGE_SIZE
from checks.models import CheckRequest, CheckRequestResult

URL = reverse("check_list")


def make_organization(name, vat_number):
    return Organization.objects.create(
        name=name, address="Street 1", vat_number=vat_number, terms_accepted_at="2026-11-01T10:00:00Z"
    )


def make_user(email, organization, **roles):
    return User.objects.create_user(email=email, password="StrongPassword123!", organization=organization, **roles)


def make_request(
    organization,
    user,
    vat_number="ATU12345678",
    company_name="Muster Bau GmbH",
    received_at=None,
    results=(("vatValid", "TRUE", ""),),
    channel=CheckRequest.CHANNEL_API,
):
    received_at = received_at or datetime(2026, 11, 20, 9, 0, tzinfo=UTC)
    check_request = CheckRequest.objects.create(
        organization=organization,
        requested_by=user,
        requested_by_name=user.get_full_name() or user.email,
        channel=channel,
        vat_number=vat_number,
        company_name=company_name,
        received_at=received_at,
        completed_at=received_at + timedelta(seconds=3),
    )
    CheckRequestResult.objects.bulk_create(
        CheckRequestResult(
            request=check_request,
            position=position,
            check_name=check,
            result=result,
            reason=reason,
            source="VIES",
            details=details[0] if details else {},
        )
        for position, (check, result, reason, *details) in enumerate(results)
    )
    return check_request


@pytest.fixture
def organization(db):
    return make_organization("Beispiel Bau GmbH", "ATU11111111")


@pytest.fixture
def reviewer(organization):
    return make_user("review@example.com", organization, is_review_user=True, first_name="Rita", last_name="Review")


@pytest.fixture
def requester(organization):
    return make_user("anna@example.com", organization, is_request_user=True, first_name="Anna", last_name="Beispiel")


def listed_ids(response):
    return [str(check_request.id) for check_request in response.context["page"]]


def get_list(client, user, **params):
    client.force_login(user)
    return client.get(URL, params)


# Permissions (SRS Appendix A)


def test_review_user_sees_all_requests_of_the_organization(client, reviewer, requester):
    """REQ-FUNC-052: a Review User lists every request of the own organization, also other users' requests."""
    own = make_request(reviewer.organization, reviewer)
    others = make_request(requester.organization, requester, vat_number="DE123456789")

    response = get_list(client, reviewer)

    assert response.status_code == 200
    assert set(listed_ids(response)) == {str(own.id), str(others.id)}
    assert "DE123456789" in response.content.decode()


def test_org_admin_sees_the_list(client, organization, requester):
    """REQ-FUNC-052: Org Admins may list the organization's requests too."""
    admin = make_user("admin@example.com", organization, is_org_admin=True)
    check_request = make_request(organization, requester)

    response = get_list(client, admin)

    assert response.status_code == 200
    assert listed_ids(response) == [str(check_request.id)]


def test_user_without_any_role_is_refused(client, organization, requester):
    """REQ-FUNC-012: a member of the organization without a role sees no checks (Appendix A)."""
    make_request(organization, requester)
    no_role = make_user("norole@example.com", organization)

    response = get_list(client, no_role)

    assert response.status_code == 403


def test_super_admin_never_sees_request_content(client, organization, requester):
    """REQ-FUNC-063: the Super Admin has no organization and gets no list of check requests."""
    make_request(organization, requester, company_name="Secret Partner GmbH")
    super_admin = User.objects.create_superuser(email="super@example.com", password="StrongPassword123!")

    response = get_list(client, super_admin)

    assert response.status_code == 403
    assert "Secret Partner" not in response.content.decode()


def test_anonymous_user_is_sent_to_login(client, db):
    """REQ-FUNC-012: permissions are checked server-side; without login the list is not shown."""
    response = client.get(URL)

    assert response.status_code == 302
    assert response.url.startswith(reverse("oidc_authentication_init"))


def test_requests_of_another_organization_are_never_listed(client, reviewer):
    """REQ-FUNC-013: the list only contains requests of the user's own organization, also with filters."""
    other_org = make_organization("Andere Bau GmbH", "ATU22222222")
    other_user = make_user("other@example.com", other_org, is_request_user=True)
    make_request(other_org, other_user, vat_number="ATU99999999", company_name="Other Partner")

    response = get_list(client, reviewer, vat_number="ATU99999999")

    assert listed_ids(response) == []
    assert "Other Partner" not in response.content.decode()


def test_navigation_links_to_the_list_for_every_role_that_sees_checks(client, organization, reviewer, requester):
    """REQ-INT-006, REQ-FUNC-055: Review Users and Request Users find the list in the menu; without a role, no link."""
    link = f'href="{URL}"'  # exact, because "New check" links to /checks/new
    for user in (reviewer, requester):
        client.force_login(user)
        assert link in client.get(reverse("home")).content.decode()

    client.force_login(make_user("norole@example.com", organization))
    assert link not in client.get(reverse("home")).content.decode()


# Filters (REQ-FUNC-052)


def test_date_range_filter_includes_both_days(client, reviewer, requester):
    """REQ-FUNC-052: from and to are inclusive UTC days."""
    org = reviewer.organization
    before = make_request(org, requester, received_at=datetime(2026, 11, 9, 23, 59, tzinfo=UTC))
    first_day = make_request(org, requester, received_at=datetime(2026, 11, 10, 0, 0, tzinfo=UTC))
    last_day = make_request(org, requester, received_at=datetime(2026, 11, 12, 23, 59, 59, tzinfo=UTC))
    after = make_request(org, requester, received_at=datetime(2026, 11, 13, 0, 0, tzinfo=UTC))

    response = get_list(client, reviewer, date_from="2026-11-10", date_to="2026-11-12")

    ids = set(listed_ids(response))
    assert ids == {str(first_day.id), str(last_day.id)}
    assert str(before.id) not in ids and str(after.id) not in ids


@pytest.mark.parametrize("date_to", ["9999-12-31", "0001-01-01"])
def test_extreme_dates_do_not_fail(client, reviewer, requester, date_to):
    """REQ-FUNC-052, REQ-INT-012: the last and first possible dates are valid filters, never a server error."""
    check_request = make_request(reviewer.organization, requester)

    response = get_list(client, reviewer, date_to=date_to)

    assert response.status_code == 200
    expected = [str(check_request.id)] if date_to.startswith("9999") else []
    assert listed_ids(response) == expected


def test_end_date_before_start_date_is_rejected(client, reviewer, requester):
    """REQ-FUNC-052: an impossible date range shows an error instead of a list."""
    make_request(reviewer.organization, requester)

    response = get_list(client, reviewer, date_from="2026-11-12", date_to="2026-11-10")

    assert response.status_code == 200
    assert response.context["page"] is None
    assert "date_to" in response.context["form"].errors


def test_vat_number_filter_normalizes_the_input(client, reviewer, requester):
    """REQ-FUNC-052, REQ-FUNC-030: the VAT filter is normalized like the check input and matches a part."""
    match = make_request(reviewer.organization, requester, vat_number="ATU12345678")
    make_request(reviewer.organization, requester, vat_number="DE123456789")

    response = get_list(client, reviewer, vat_number="atu 123.45")

    assert listed_ids(response) == [str(match.id)]


def test_company_name_filter_ignores_case(client, reviewer, requester):
    """REQ-FUNC-052: the company name filter is case-insensitive and matches a part of the name."""
    match = make_request(reviewer.organization, requester, company_name="Muster Bau GmbH")
    make_request(reviewer.organization, requester, company_name="Andere Firma OG")

    response = get_list(client, reviewer, company_name="muster bau")

    assert listed_ids(response) == [str(match.id)]


def test_company_name_filter_finds_the_name_registered_in_vies(client, reviewer, requester):
    """REQ-FUNC-052, REQ-FUNC-030, REQ-FUNC-032: a check started with only a VAT number is found by the VIES name."""
    vat_only = make_request(
        reviewer.organization,
        requester,
        company_name="",
        results=(
            ("vatValid", "TRUE", ""),
            ("nameMatchesVat", "NOT_APPLICABLE", "", {"registeredName": "MUSTER BAU GMBH"}),
        ),
    )
    make_request(
        reviewer.organization,
        requester,
        company_name="",
        results=(("nameMatchesVat", "NOT_APPLICABLE", "", {"registeredName": "Andere Firma OG"}),),
    )

    response = get_list(client, reviewer, company_name="muster bau")

    assert listed_ids(response) == [str(vat_only.id)]


def test_company_name_filter_lists_a_request_once_when_typed_and_registered_names_match(client, reviewer, requester):
    """REQ-FUNC-052: a request whose typed and registered names both match appears once."""
    both = make_request(
        reviewer.organization,
        requester,
        company_name="Muster Bau GmbH",
        results=(("nameMatchesVat", "TRUE", "", {"registeredName": "MUSTER BAU GMBH"}),),
    )

    assert listed_ids(get_list(client, reviewer, company_name="muster")) == [str(both.id)]


def test_user_filter_matches_name_and_email(client, reviewer, requester):
    """REQ-FUNC-052: the requesting user is found by name or by email address."""
    by_anna = make_request(reviewer.organization, requester)
    make_request(reviewer.organization, reviewer)

    assert listed_ids(get_list(client, reviewer, requested_by="anna beispiel")) == [str(by_anna.id)]
    assert listed_ids(get_list(client, reviewer, requested_by="anna@")) == [str(by_anna.id)]


def test_user_filter_finds_requests_of_deleted_users(client, reviewer, requester):
    """REQ-FUNC-052, REQ-FUNC-050: requests keep the requester's name after the user is deleted, and stay findable."""
    check_request = make_request(reviewer.organization, requester)
    requester.delete()

    response = get_list(client, reviewer, requested_by="Anna")

    assert listed_ids(response) == [str(check_request.id)]


def test_result_filter_finds_requests_with_any_check_with_that_result(client, reviewer, requester):
    """REQ-FUNC-052: the result filter lists requests where at least one check has the result, each once."""
    org = reviewer.organization
    two_unknown = make_request(
        org,
        requester,
        results=(("vatValid", "UNKNOWN", "SOURCE_UNAVAILABLE"), ("nameMatchesVat", "UNKNOWN", "SOURCE_UNAVAILABLE")),
    )
    make_request(org, requester, results=(("vatValid", "TRUE", ""), ("nameMatchesVat", "TRUE", "")))

    response = get_list(client, reviewer, result="UNKNOWN")

    assert listed_ids(response) == [str(two_unknown.id)]


def test_result_filter_can_be_limited_to_one_check(client, reviewer, requester):
    """REQ-FUNC-052: with a check chosen, only that check's result counts."""
    org = reviewer.organization
    vat_false = make_request(org, requester, results=(("vatValid", "FALSE", ""), ("nameMatchesVat", "TRUE", "")))
    name_false = make_request(org, requester, results=(("vatValid", "TRUE", ""), ("nameMatchesVat", "FALSE", "")))

    response = get_list(client, reviewer, check_name="vatValid", result="FALSE")

    assert listed_ids(response) == [str(vat_false.id)]
    assert str(name_false.id) not in listed_ids(response)


def test_check_without_result_is_rejected(client, reviewer):
    """REQ-FUNC-052: choosing a check without a result to look for shows an error under the check."""
    response = get_list(client, reviewer, check_name="vatValid")

    assert response.context["page"] is None
    assert "check_name" in response.context["form"].errors


def test_unknown_results_are_shown_with_their_reason(client, reviewer, requester):
    """REQ-FUNC-052: results are listed as stored; UNKNOWN keeps its reason and is not turned into pass or fail."""
    make_request(reviewer.organization, requester, results=(("vatValid", "UNKNOWN", "SOURCE_UNAVAILABLE"),))

    content = get_list(client, reviewer).content.decode()

    # Shown as stored, in the amber "could not be checked" badge (SCRUM-75), never as a pass or a fail.
    assert 'vatValid: <span class="result result-unknown">' in content
    assert "(could not be checked)</span></span> / SOURCE_UNAVAILABLE" in content


def test_filters_combine(client, reviewer, requester):
    """REQ-FUNC-052: several filters narrow the list together."""
    org = reviewer.organization
    match = make_request(org, requester, company_name="Muster Bau GmbH", results=(("vatValid", "FALSE", ""),))
    make_request(org, requester, company_name="Muster Bau GmbH", results=(("vatValid", "TRUE", ""),))
    make_request(org, reviewer, company_name="Muster Bau GmbH", results=(("vatValid", "FALSE", ""),))

    response = get_list(client, reviewer, company_name="muster", requested_by="anna", result="FALSE")

    assert listed_ids(response) == [str(match.id)]


# Sorting and paging (REQ-FUNC-052, REQ-PERF-005)


def test_empty_organization_gets_its_own_message(client, reviewer, requester):
    """REQ-FUNC-052: an organization without checks is told so, instead of "no match" for its filters."""
    assert "Your organization has no checks yet." in get_list(client, reviewer).content.decode()

    make_request(reviewer.organization, requester)
    content = get_list(client, reviewer, company_name="nothing like this").content.decode()

    assert "No checks match these filters." in content
    assert "no checks yet" not in content


def test_newest_request_comes_first_by_default(client, reviewer, requester):
    """REQ-FUNC-052: without a sort key the list is sorted by date, newest first."""
    org = reviewer.organization
    old = make_request(org, requester, received_at=datetime(2026, 11, 1, tzinfo=UTC))
    new = make_request(org, requester, received_at=datetime(2026, 11, 2, tzinfo=UTC))

    assert listed_ids(get_list(client, reviewer)) == [str(new.id), str(old.id)]


@pytest.mark.parametrize(
    ("sort", "expected"),
    [
        ("name", ["Alpha", "Beta", "Gamma"]),
        ("-name", ["Gamma", "Beta", "Alpha"]),
        ("received", ["Beta", "Gamma", "Alpha"]),
    ],
)
def test_list_can_be_sorted(client, reviewer, requester, sort, expected):
    """REQ-FUNC-052: the list can be sorted by the offered columns, in both directions."""
    org = reviewer.organization
    make_request(org, requester, company_name="Beta", received_at=datetime(2026, 11, 1, tzinfo=UTC))
    make_request(org, requester, company_name="Gamma", received_at=datetime(2026, 11, 2, tzinfo=UTC))
    make_request(org, requester, company_name="Alpha", received_at=datetime(2026, 11, 3, tzinfo=UTC))

    response = get_list(client, reviewer, sort=sort)

    assert [check_request.company_name for check_request in response.context["page"]] == expected


def test_unknown_sort_key_falls_back_to_newest_first(client, reviewer, requester):
    """REQ-FUNC-052: an unknown sort key (e.g. an old bookmark) is ignored, so no other field can be ordered by."""
    org = reviewer.organization
    old = make_request(org, requester, received_at=datetime(2026, 11, 1, tzinfo=UTC))
    new = make_request(org, requester, received_at=datetime(2026, 11, 2, tzinfo=UTC))

    response = get_list(client, reviewer, sort="organization__name", company_name="muster")

    assert response.status_code == 200
    assert listed_ids(response) == [str(new.id), str(old.id)]


def test_list_is_paged_and_page_links_keep_the_filters(client, reviewer, requester):
    """REQ-FUNC-052, REQ-PERF-005: the list is paged, and moving between pages keeps filters and sorting."""
    org = reviewer.organization
    start = datetime(2026, 11, 1, tzinfo=UTC)
    for minute in range(PAGE_SIZE + 1):
        make_request(org, requester, received_at=start + timedelta(minutes=minute))

    first = get_list(client, reviewer, company_name="muster", sort="received")
    second = get_list(client, reviewer, company_name="muster", sort="received", page=2)

    assert len(first.context["page"]) == PAGE_SIZE
    assert len(second.context["page"]) == 1
    assert set(listed_ids(first)).isdisjoint(listed_ids(second))
    assert "?company_name=muster&amp;sort=received&amp;page=2" in first.content.decode()


def test_query_count_does_not_grow_with_the_page(client, reviewer, requester):
    """REQ-PERF-003: the results of all listed requests are loaded together, not one query per row."""

    def queries_for_list():
        client.force_login(reviewer)
        with CaptureQueriesContext(connection) as queries:
            response = client.get(URL)
        assert response.status_code == 200
        return len(queries)

    def add_requests(count):
        for _ in range(count):
            make_request(
                reviewer.organization, requester, results=(("vatValid", "TRUE", ""), ("nameMatchesVat", "TRUE", ""))
            )

    add_requests(1)
    with_one = queries_for_list()
    add_requests(19)

    assert queries_for_list() == with_one
