"""SCRUM-104: the app on a phone, with empty states and errors that name the fix."""

import re
import uuid
from pathlib import Path

from django.contrib.staticfiles import finders
from django.test import RequestFactory
from django.urls import reverse
from django.utils import translation
from django.views.defaults import server_error

from tests.test_checks_api import make_user


def test_unknown_page_names_the_fix_in_the_users_language(client, db):
    """REQ-INT-005: a mistyped address gets a 404 page that says what to do, in German for a German browser."""
    response = client.get("/no-such-page/", HTTP_ACCEPT_LANGUAGE="de-AT")
    assert response.status_code == 404
    page = response.content.decode()
    assert "Seite nicht gefunden" in page
    assert f'href="{reverse("home")}"' in page


def test_server_error_page_names_the_fix_without_technical_details():
    """REQ-INT-005: a server error shows a page that says to try again, with no stack trace."""
    with translation.override("en"):  # no middleware here to pick the language
        response = server_error(RequestFactory().get("/"))
    page = response.content.decode()
    assert response.status_code == 500
    assert "Please try again later." in page
    assert "Traceback" not in page


def test_api_not_found_names_the_fix(client, db):
    """REQ-INT-005: asking for an unknown check says where to find the right ID."""
    client.force_login(make_user(is_request_user=True))
    error = client.get(f"/api/v1/checks/{uuid.uuid4()}").json()["error"]
    assert error["code"] == "NOT_FOUND"
    assert "Check the ID in the list of checks." in error["message"]


def test_wide_tables_scroll_on_a_phone(client, db):
    """REQ-INT-003: a table scrolls sideways inside its box, so a 360 px page doesn't get wider than the screen."""
    client.force_login(make_user(is_request_user=True))
    page = client.get(reverse("api_tokens")).content.decode()
    assert '<meta name="viewport" content="width=device-width, initial-scale=1">' in page
    assert '<div class="table-scroll"><table>' in page
    assert "/static/css/app.css" in page
    css = Path(finders.find("css/app.css")).read_text(encoding="utf-8")
    assert re.search(r"\.table-scroll \{ overflow-x: auto;", css)


def test_every_list_has_an_empty_state(client, db):
    """REQ-INT-005: the checks and token lists say they are empty instead of showing a bare table."""
    client.force_login(make_user(is_request_user=True))
    assert "You haven't started any checks yet." in client.get(reverse("check_list")).content.decode()
    assert "No tokens yet." in client.get(reverse("api_tokens")).content.decode()
