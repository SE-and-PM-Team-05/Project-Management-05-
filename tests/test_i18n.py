"""SCRUM-36: the app in German or English."""

import json
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from django.conf import settings
from django.urls import reverse

from accounts.management.commands.compile_translations import mo_bytes, parse_po
from tests.test_checks_api import make_user, post

PO = Path(settings.BASE_DIR) / "locale" / "de" / "LC_MESSAGES" / "django.po"


def test_german_browser_gets_german_pages(client, db):
    """REQ-INT-001: a browser set to de-AT shows German."""
    page = client.get(reverse("home"), HTTP_ACCEPT_LANGUAGE="de-AT,de;q=0.9").content.decode()
    assert 'lang="de"' in page
    assert "Prüfen Sie Ihre Geschäftspartner automatisch" in page


def test_other_browser_languages_get_english(client, db):
    """REQ-INT-001: a browser set to fr-FR shows English, the default."""
    page = client.get(reverse("home"), HTTP_ACCEPT_LANGUAGE="fr-FR,fr;q=0.9").content.decode()
    assert 'lang="en"' in page
    assert "Check your business partners automatically" in page


def test_manual_language_choice_survives_logout_and_login(client, db):
    """REQ-INT-002: the language picked in the menu overrides the browser and outlasts the session."""
    user = make_user(is_request_user=True)
    client.force_login(user)
    response = client.post(reverse("set_language"), {"language": "de", "next": "/"}, HTTP_ACCEPT_LANGUAGE="en")
    assert response.cookies[settings.LANGUAGE_COOKIE_NAME]["max-age"] == settings.LANGUAGE_COOKIE_AGE

    client.post(reverse("oidc_logout"))  # the app's own logout; unlike client.logout() it keeps the browser's cookies
    assert "_auth_user_id" not in client.session
    client.force_login(user)
    page = client.get(reverse("home"), HTTP_ACCEPT_LANGUAGE="en").content.decode()
    assert "Neue Prüfung" in page


def test_api_messages_follow_the_language_but_codes_do_not(client, db):
    """REQ-FUNC-049: a German user gets a German message with the same language-neutral code."""
    client.force_login(make_user(is_request_user=True))
    english = post(client, {"vatNumber": "US123"}).json()["error"]
    client.cookies[settings.LANGUAGE_COOKIE_NAME] = "de"
    german = post(client, {"vatNumber": "US123"}).json()["error"]
    assert german["code"] == english["code"] == "INVALID_INPUT"
    assert english["message"] == "Some fields are invalid."
    assert german["message"] == "Einige Felder sind ungültig."


def test_compiled_catalog_matches_its_source():
    """REQ-INT-001: the committed django.mo is up to date; run `python manage.py compile_translations` if not."""
    assert PO.with_suffix(".mo").read_bytes() == mo_bytes(parse_po(PO.read_text(encoding="utf-8")))


def test_every_german_entry_is_translated():
    """REQ-INT-001: no German entry is left empty, so no English text shows up on a German page."""
    entries = parse_po(PO.read_text(encoding="utf-8"))
    assert [msgid for msgid, msgstr in entries.items() if msgid and not all(msgstr.split("\0"))] == []


def test_keycloak_pages_open_in_the_apps_language(client, db):
    """REQ-INT-001: Keycloak gets the app's language; the realm offers German, so its pages and emails can be German."""
    location = client.get(reverse("oidc_authentication_init"), HTTP_ACCEPT_LANGUAGE="de-AT")["Location"]
    assert parse_qs(urlsplit(location).query)["ui_locales"] == ["de"]
    client.cookies[settings.LANGUAGE_COOKIE_NAME] = "en"
    location = client.get(reverse("oidc_authentication_init"), HTTP_ACCEPT_LANGUAGE="de-AT")["Location"]
    assert parse_qs(urlsplit(location).query)["ui_locales"] == ["en"]

    realm_file = Path(settings.BASE_DIR) / "keycloak" / "bizpartnercheck-realm.json"
    realm = json.loads(realm_file.read_text(encoding="utf-8"))
    assert realm["internationalizationEnabled"] is True
    assert set(realm["supportedLocales"]) == {"en", "de"}
