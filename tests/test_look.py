"""SCRUM-75: one shared stylesheet, messages at the top, check results as text plus colour."""

import re
from pathlib import Path

import pytest
from django.conf import settings
from django.contrib.staticfiles import finders
from django.urls import reverse

from accounts.models import ApiToken
from checks.templatetags.results import result_badge
from tests.test_checks_api import make_user

TEMPLATES = Path(settings.BASE_DIR) / "templates"
# Django admin overrides keep the admin's own look.
APP_TEMPLATES = sorted(p for p in TEMPLATES.rglob("*.html") if "admin" not in p.relative_to(TEMPLATES).parts)


def test_every_page_uses_the_shared_stylesheet(client, db):
    """REQ-INT-003: base.html and the standalone 500 page load static/css/app.css, which exists."""
    assert finders.find("css/app.css")
    assert "/static/css/app.css" in client.get(reverse("home")).content.decode()
    assert "{% static 'css/app.css' %}" in (TEMPLATES / "500.html").read_text(encoding="utf-8")


@pytest.mark.parametrize("path", APP_TEMPLATES, ids=lambda p: str(p.relative_to(TEMPLATES)))
def test_no_page_has_its_own_styles(path):
    """REQ-INT-003: styles live only in app.css, so every page looks the same; no <style> block or style="…"."""
    text = path.read_text(encoding="utf-8")
    assert "<style" not in text
    assert not re.search(r"\sstyle=", text)


@pytest.mark.parametrize(
    ("check", "result", "kind", "meaning"),
    [
        ("vatValid", "TRUE", "ok", "as expected"),
        ("listedAsFakeCompany", "TRUE", "bad", "not as expected"),  # TRUE is not always good (SRS 3.2.4)
        ("vatValid", "UNKNOWN", "unknown", "could not be checked"),
        ("onHfuList", "TRUE", "neutral", "for information only"),
        ("inCompanyRegister", "NOT_APPLICABLE", "neutral", "for information only"),
        ("newCheckWithoutExpectedValue", "TRUE", "bad", "not as expected"),  # as all_checks_passed()
    ],
)
def test_results_show_text_and_colour_never_colour_alone(check, result, kind, meaning):
    """REQ-INT-004: the stored value is shown as text; colour, symbol and a screen-reader word say if it's expected."""
    badge = str(result_badge(result, check))
    assert f'class="result result-{kind}"' in badge
    assert f" {result}<" in badge
    assert f"({meaning})" in badge


def test_success_message_is_shown_at_the_top_of_the_page(client, db):
    """REQ-INT-005: after an action the page says what happened, in the message area above the content."""
    user = make_user(is_request_user=True)
    token, _ = ApiToken.issue(user, "ERP", created_by=user)
    client.force_login(user)
    page = client.post(reverse("revoke_api_token", args=[token.pk]), follow=True).content.decode()
    messages = page.index('<div class="messages">')
    assert 'class="message message-success" role="status"' in page
    assert messages < page.index("<h1>")
    assert page.count("revoked. Calls with it are rejected") == 1


@pytest.mark.parametrize("path", APP_TEMPLATES, ids=lambda p: str(p.relative_to(TEMPLATES)))
def test_every_table_scrolls_on_a_phone(path):
    """REQ-INT-003: every table sits in a .table-scroll box, so a 360 px page never gets wider than the screen."""
    text = path.read_text(encoding="utf-8")
    assert text.count("<table") == text.count('<div class="table-scroll"><table')
