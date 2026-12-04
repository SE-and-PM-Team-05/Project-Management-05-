"""Privacy notice and Impressum, public and linked from every page (REQ-COMP-001, docs/compliance.md)."""

import re
from pathlib import Path

import pytest
from django.utils import timezone

from accounts.models import Organization, User
from legal.checks import contact_email_is_set

TEMPLATES = Path(__file__).resolve().parent.parent / "templates"


def has_both_links(response):
    page = response.content.decode()
    return 'href="/privacy/"' in page and 'href="/imprint/"' in page


@pytest.fixture
def operator(settings):
    settings.OPERATOR_NAME = "BizPartnerCheck – Team 05"
    settings.OPERATOR_ADDRESS = "Piaristengasse 1\n3500 Krems, Austria"
    settings.CONTACT_EMAIL = "team05@example.com"


@pytest.mark.parametrize("url", ["/privacy/", "/imprint/"])
def test_both_pages_are_public_and_name_the_operator(client, db, operator, url):
    """REQ-COMP-001: readable before anybody registers, with name, address and contact (ECG § 5, GDPR Art. 13)."""
    response = client.get(url)
    assert response.status_code == 200
    page = response.content.decode()
    assert "BizPartnerCheck – Team 05" in page
    assert "Piaristengasse 1<br>3500 Krems, Austria" in page
    assert 'href="mailto:team05@example.com"' in page


def test_the_privacy_notice_covers_what_gdpr_article_13_asks(client, db, operator):
    """REQ-COMP-001: purposes and legal bases, recipients and where they are, retention, rights, the authority."""
    page = client.get("/privacy/").content.decode()
    for text in ("Art. 6(1)(b)", "Art. 6(1)(f)", "Render", "Neon", "Brevo", "GitHub", "How long we keep it",
                 "Art. 15–21", "Datenschutzbehörde", "don't use analytics"):  # fmt: skip
        assert text.lower() in page.lower(), text


@pytest.mark.parametrize("path", sorted(TEMPLATES.rglob("*.html")), ids=lambda p: str(p.relative_to(TEMPLATES)))
def test_every_app_page_gets_the_footer(path):
    """REQ-COMP-001: every page template extends base.html, whose footer has both links; the admin site has its
    own footer (admin/base_site.html)."""
    text = path.read_text(encoding="utf-8")
    if path.name == "base.html" or path.parent.name == "admin":
        assert "{% url 'privacy' %}" in text and "{% url 'imprint' %}" in text
    else:
        assert re.search(r'{%\s*extends\s+"base\.html"\s*%}', text)


@pytest.fixture
def member(db):
    org = Organization.objects.create(
        name="Beispiel Bau GmbH", address="Hauptstraße 1", vat_number="ATU99999999", is_verified=True,
        terms_accepted_at=timezone.now(),
    )  # fmt: skip
    return User.objects.create_user(
        email="anna@beispielbau.at", organization=org, is_org_admin=True, is_request_user=True, is_review_user=True
    )


@pytest.mark.parametrize("url", ["/", "/terms/", "/privacy/", "/imprint/", "/does-not-exist/", "/admin/login/"])
def test_public_pages_link_both(client, db, url):
    """REQ-COMP-001: also the 404 page and the admin login."""
    assert has_both_links(client.get(url))


@pytest.mark.parametrize("url", ["/checks/", "/checks/new", "/tokens/", "/team/"])
def test_logged_in_pages_link_both(client, member, url):
    """REQ-COMP-001: the pages behind the login carry the same footer."""
    client.force_login(member)
    response = client.get(url)
    assert response.status_code == 200
    assert has_both_links(response)


def test_deploy_check_warns_without_a_contact_address(settings):
    """REQ-COMP-001: `check --deploy` in CI fails if the Impressum would have no contact address."""
    settings.CONTACT_EMAIL = ""
    assert [w.id for w in contact_email_is_set(None)] == ["legal.W001"]
    settings.CONTACT_EMAIL = "team05@example.com"
    assert contact_email_is_set(None) == []
