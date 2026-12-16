"""Privacy notice and Impressum on every page; emails are transactional only (SRS 3.5.8)."""

import ast
from pathlib import Path

import pytest
from django.template.loader import render_to_string
from django.urls import reverse

BASE_DIR = Path(__file__).resolve().parent.parent
TEMPLATES = BASE_DIR / "templates"
# Pages that don't extend base.html and carry the links themselves (500.html, the admin) or aren't pages.
NOT_BASED_ON_BASE_HTML = {"base.html", "500.html", "legal/_operator.html"}


def assert_links_to_legal_pages(html):
    assert f'href="{reverse("privacy")}"' in html
    assert f'href="{reverse("impressum")}"' in html


@pytest.mark.parametrize("page", ["home", "terms", "privacy", "impressum", "register", "admin:login"])
def test_pages_link_privacy_notice_and_impressum(client, db, page):
    """REQ-COMP-001: the privacy notice and the Impressum are linked from every page, also the admin login."""
    response = client.get(reverse(page))
    assert response.status_code in (200, 302)
    if response.status_code == 200:
        assert_links_to_legal_pages(response.content.decode())


def test_error_pages_link_privacy_notice_and_impressum(client, db, settings):
    """REQ-COMP-001: the 404 and 500 pages carry the links too."""
    settings.DEBUG = False
    assert_links_to_legal_pages(client.get("/no-such-page/").content.decode())
    assert_links_to_legal_pages(render_to_string("500.html"))


def test_every_page_template_extends_base_html():
    """REQ-COMP-001: a new page gets the footer links only through base.html, so every page template extends it."""
    missing = []
    for path in TEMPLATES.rglob("*.html"):
        name = path.relative_to(TEMPLATES).as_posix()
        if name in NOT_BASED_ON_BASE_HTML or name.startswith("admin/"):
            continue
        if '{% extends "base.html" %}' not in path.read_text(encoding="utf-8"):
            missing.append(name)
    assert missing == []


def test_legal_pages_show_the_configured_operator(client, db, settings):
    """REQ-COMP-001: the operator's name, address and contact email come from the LEGAL_* settings."""
    settings.LEGAL_OPERATOR_NAME = "Team 05 BizPartnerCheck"
    settings.LEGAL_OPERATOR_ADDRESS = "Piaristengasse 1\n3500 Krems"
    settings.LEGAL_CONTACT_EMAIL = "privacy@example.org"
    for page in ("privacy", "impressum"):
        html = client.get(reverse(page)).content.decode()
        assert "Team 05 BizPartnerCheck" in html
        assert "Piaristengasse 1<br>3500 Krems" in html
        assert 'href="mailto:privacy@example.org"' in html


def test_legal_pages_say_when_the_operator_is_missing(client, db, settings):
    """REQ-COMP-001: an unset operator is visible on the page instead of an empty Impressum."""
    settings.LEGAL_OPERATOR_NAME = ""
    assert "Not configured yet." in client.get(reverse("impressum")).content.decode()


def test_legal_pages_in_german(client, db):
    """REQ-COMP-001, REQ-INT-001: both pages and their links exist in German."""
    html = client.get(reverse("privacy"), HTTP_ACCEPT_LANGUAGE="de").content.decode()
    assert "<h1>Datenschutzerklärung</h1>" in html
    assert ">Impressum</a>" in html


def mail_senders():
    """(module, function) pairs of every call to Django's mail API outside the tests."""
    mail_api = {"send_mail", "send_mass_mail", "mail_admins", "mail_managers", "EmailMessage", "EmailMultiAlternatives"}
    found = []
    for path in BASE_DIR.rglob("*.py"):
        relative = path.relative_to(BASE_DIR)
        if relative.parts[0] in ("tests", ".venv", "venv", "staticfiles") or "migrations" in relative.parts:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for function in ast.walk(tree):
            if not isinstance(function, ast.FunctionDef):
                continue
            for node in ast.walk(function):
                if isinstance(node, ast.Call):
                    name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
                    if name in mail_api:
                        found.append((relative.as_posix(), function.name))
    return found


# Every place that sends email, and why it is allowed under REQ-COMP-006. Keycloak sends the verification and
# password reset emails itself.
ALLOWED_MAIL_SENDERS = {
    # The invitation to join an organization: the user's own action triggers it.
    ("accounts/views.py", "invite_member"),
    # Operational alerts (REQ-OBS-003) to the team's own ALERT_EMAILS, never to customers; no customer data in them.
    ("monitoring/alerts.py", "notify"),
}


def test_the_app_sends_only_transactional_emails():
    """REQ-COMP-006, REQ-OBS-003: emails are transactional only: the invitation, and alerts to the team. A new
    email has to be added to ALLOWED_MAIL_SENDERS on purpose, after checking it is transactional."""
    assert set(mail_senders()) == ALLOWED_MAIL_SENDERS
