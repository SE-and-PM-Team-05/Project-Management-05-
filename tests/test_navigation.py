"""SCRUM-95: every page a user may use is linked from the menu, and no other page (REQ-INT-006)."""

import pytest
from django.urls import reverse

from accounts.models import User
from tests.test_checks_api import make_user

TEAM = reverse("team_members")
TOKENS = reverse("api_tokens")
TERMS = reverse("terms")
NEW_CHECK = reverse("check_form")
AUDIT = reverse("audit_log")


def menu_page(client, user):
    client.force_login(user)
    return client.get(reverse("home")).content.decode()


@pytest.mark.parametrize(
    "roles, linked, not_linked",
    [
        ({"is_request_user": True}, [TOKENS, NEW_CHECK], [TEAM, AUDIT]),
        ({"is_review_user": True}, [TOKENS], [TEAM, NEW_CHECK, AUDIT]),
        ({"is_org_admin": True}, [TOKENS, TEAM, AUDIT], [NEW_CHECK]),
    ],
    ids=["request-user", "review-user", "org-admin"],
)
def test_menu_shows_exactly_the_pages_the_roles_allow(client, db, roles, linked, not_linked):
    """REQ-INT-006: the menu links each page the user's roles allow, and each linked page opens."""
    user = make_user(**roles)
    page = menu_page(client, user)
    for url in linked:
        assert f'href="{url}"' in page
        assert client.get(url).status_code == 200
    for url in not_linked:
        assert f'href="{url}"' not in page
        assert client.get(url).status_code == 403


def test_user_without_organization_sees_no_organization_pages(client, db):
    """REQ-INT-006: a logged-in user without an organization gets no team or token links, even with a role flag."""
    user = User.objects.create_user(email="new@example.at", password="x", is_org_admin=True)
    page = menu_page(client, user)
    assert f'href="{TEAM}"' not in page
    assert f'href="{TOKENS}"' not in page
    assert f'href="{AUDIT}"' not in page
    assert f'href="{reverse("register")}"' in page  # the page they can use, linked from the home page


@pytest.mark.parametrize("page", ["home", "terms"])
def test_every_page_links_to_the_terms_and_home(client, db, page):
    """REQ-INT-006: the footer links to the terms of use, and the site name to the home page, on every page."""
    html = client.get(reverse(page)).content.decode()
    assert f'href="{TERMS}"' in html
    assert f'href="{reverse("home")}"' in html


def test_logged_in_pages_link_to_the_terms_too(client, db):
    """REQ-INT-006: the terms link is in the footer of pages behind the login as well."""
    client.force_login(make_user(is_org_admin=True))
    for url in (TEAM, TOKENS):
        assert f'href="{TERMS}"' in client.get(url).content.decode()


@pytest.mark.parametrize("page", ["invite_member", "edit_member"])
def test_team_subpages_link_back_to_the_team(client, db, page):
    """REQ-INT-006: pages under the team page link back to it."""
    admin = make_user(is_org_admin=True)
    client.force_login(admin)
    url = reverse(page, args=[admin.id]) if page == "edit_member" else reverse(page)
    assert f'href="{TEAM}"' in client.get(url).content.decode()
