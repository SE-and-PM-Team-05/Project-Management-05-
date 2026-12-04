"""Security headers and no inline scripts (REQ-SEC-008, docs/security/owasp-top-10.md, A02 and A05)."""

import re
from pathlib import Path
from urllib.parse import urlparse

import pytest

ROOT = Path(__file__).resolve().parent.parent
TEMPLATES = ROOT / "templates"
# onclick="…", onload=…: an event handler attribute is an inline script.
INLINE_HANDLER = re.compile(r"<[^>]*\son[a-z]+\s*=", re.IGNORECASE)
# A <script> element without src=…: its body would be an inline script.
INLINE_SCRIPT = re.compile(r"<script(?![^>]*\ssrc=)[^>]*>", re.IGNORECASE)


@pytest.mark.parametrize("url", ["/", "/terms/", "/privacy/", "/api/v1/health", "/admin/login/"])
def test_every_answer_has_a_content_security_policy(client, db, url, settings):
    """REQ-SEC-008: scripts only from our own files, no framing, no plugins, forms only to us and Keycloak."""
    csp = client.get(url)["Content-Security-Policy"]
    directives = dict(d.strip().split(" ", 1) for d in csp.split(";"))
    assert directives["script-src"] == "'self'"
    assert directives["object-src"] == "'none'"
    assert directives["frame-ancestors"] == "'none'"
    assert directives["base-uri"] == "'self'"
    # Logging out posts to us and is redirected to Keycloak, which browsers check against form-action.
    keycloak = urlparse(settings.KEYCLOAK_REALM_URL)
    assert directives["form-action"] == f"'self' {keycloak.scheme}://{keycloak.netloc}"


def test_the_other_security_headers_are_sent(client, db):
    """REQ-SEC-008: Django's own headers plus Permissions-Policy."""
    response = client.get("/")
    assert response["X-Frame-Options"] == "DENY"
    assert response["X-Content-Type-Options"] == "nosniff"
    assert response["Referrer-Policy"] == "same-origin"
    assert "camera=()" in response["Permissions-Policy"]


def templates():
    return sorted(TEMPLATES.rglob("*.html"))


@pytest.mark.parametrize("path", templates(), ids=lambda p: str(p.relative_to(TEMPLATES)))
def test_no_template_has_an_inline_script(path):
    """REQ-SEC-008: the CSP forbids inline scripts, so a new onclick="…" or <script>…</script> would silently stop
    working in the browser; behaviour goes into static/js/app.js with a data-… attribute instead."""
    text = path.read_text(encoding="utf-8")
    assert not INLINE_HANDLER.search(text), "use data-confirm / data-print / data-select-on-click (static/js/app.js)"
    assert not INLINE_SCRIPT.search(text), "load scripts from a file with src=…"


def test_the_page_script_is_loaded_and_handles_the_data_attributes(client, db):
    """REQ-SEC-008: what the inline handlers did is done by static/js/app.js."""
    script = (ROOT / "static" / "js" / "app.js").read_text(encoding="utf-8")
    for attribute in ("data-confirm", "data-print", "data-select-on-click"):
        assert attribute in script
    assert 'src="/static/js/app.js"' in client.get("/").content.decode()
