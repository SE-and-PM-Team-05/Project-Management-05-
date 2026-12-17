"""SCRUM-85: the web form for a check (UC-05). VIES and HFU are always mocked; no test calls a real source."""

from unittest import mock

import pytest
from django.urls import reverse

from checks.models import CheckRequest
from checks.runner import run_checks
from tests.test_checks_api import URL, VALID_INPUT, make_user, vies_answer

FORM_URL = reverse("check_form")


@pytest.fixture
def vies():
    with mock.patch("checks.sources.http.requests.post", return_value=vies_answer()) as post:
        yield post


@pytest.fixture(autouse=True)
def hfu():
    with mock.patch("checks.sources.hfu.query_hfu", return_value={"dienstgeber": False, "epu": False}) as query:
        yield query


def comparable(checks):
    """The parts of each check result that don't depend on when it ran."""
    return [{k: v for k, v in check.items() if k != "dataTimestamp"} for check in checks]


def login(client, **roles):
    client.force_login(make_user(**roles))
    return client


def test_get_shows_the_form(client, db):
    """REQ-FUNC-042: a Request User gets the form, and the menu links to it."""
    page = login(client, is_request_user=True).get(FORM_URL).content.decode()
    assert 'name="vatNumber"' in page
    assert f'href="{FORM_URL}"' in page


def test_form_and_api_give_the_same_result(client, db, vies):
    """REQ-FUNC-042: the same input through the form and the API gives identical results."""
    login(client, is_request_user=True)
    api_body = client.post(URL, VALID_INPUT, content_type="application/json").json()
    response = client.post(FORM_URL, VALID_INPUT, follow=True)  # the form redirects to the stored request
    assert response.status_code == 200
    assert "Partner check ATU12345678" in response.content.decode()  # the result page (REQ-FUNC-046)
    api_request, web_request = CheckRequest.objects.order_by("received_at")
    assert comparable(web_request.to_json()["checks"]) == comparable(api_body["checks"])
    assert web_request.to_json()["partner"] == api_body["partner"]


def test_vat_number_alone_is_enough(client, db, vies):
    """REQ-FUNC-030, REQ-FUNC-042: the form, like the API, accepts a check with only a VAT number (SCRUM-93)."""
    response = login(client, is_request_user=True).post(FORM_URL, {"vatNumber": "ATU12345678"}, follow=True)
    assert "Partner check ATU12345678" in response.content.decode()
    assert CheckRequest.objects.get().to_json()["partner"] == {"vatNumber": "ATU12345678"}


def test_form_check_is_stored_as_web(client, db, vies):
    """REQ-FUNC-050: a form check is stored with channel "web" and no token name."""
    login(client, is_request_user=True).post(FORM_URL, {**VALID_INPUT, "reference": "PO-4711"})
    stored = CheckRequest.objects.get()
    assert (stored.channel, stored.token_name, stored.reference) == ("web", "", "PO-4711")


def test_req_func_037_form_has_no_license_codes(client, db, vies):
    """REQ-FUNC-037: the form no longer asks for required license codes, and a sent value is ignored (SCRUM-100)."""
    user_client = login(client, is_request_user=True)
    assert "requiredLicenseCodes" not in user_client.get(FORM_URL).content.decode()
    user_client.post(FORM_URL, {**VALID_INPUT, "requiredLicenseCodes": "A1, B2"})
    assert CheckRequest.objects.get().required_license_codes == []


def test_req_int_013_form_checks_run_gisa_without_a_budget(client, db, vies):
    """REQ-INT-013: a check from the web form runs GISA without a time budget, so every license is read."""
    with mock.patch("checks.views.run_checks", wraps=run_checks) as run:
        login(client, is_request_user=True).post(FORM_URL, VALID_INPUT)
    assert run.call_args.kwargs["without_budget"] == ("GISA",)


def test_req_int_013_api_checks_keep_the_gisa_budget(client, db, vies):
    """REQ-INT-013: a synchronous API check keeps every source's budget, GISA included."""
    with mock.patch("checks.views.run_checks", wraps=run_checks) as run:
        login(client, is_request_user=True).post(URL, VALID_INPUT, content_type="application/json")
    assert run.call_args.kwargs["without_budget"] == ()


def test_req_func_042_form_shows_a_loading_indicator(client, db):
    """REQ-FUNC-042: the form has a "checking" message, hidden until submit, and the script that shows it."""
    page = login(client, is_request_user=True).get(FORM_URL).content.decode()
    assert 'id="check-running"' in page and 'role="status"' in page and " hidden>" in page
    assert "js/check-form.js" in page


def test_invalid_input_shows_the_error_and_runs_nothing(client, db, vies):
    """REQ-FUNC-030: invalid input is shown on the form with the entered values; nothing is run or stored."""
    response = login(client, is_request_user=True).post(FORM_URL, {**VALID_INPUT, "vatNumber": "ATU1"})
    page = response.content.decode()
    assert response.status_code == 200
    assert 'name="vatNumber"' in page and 'value="ATU1"' in page
    assert "Nothing was checked" in page
    assert not vies.called
    assert not CheckRequest.objects.exists()


def test_anonymous_user_is_sent_to_login(client, db):
    """REQ-FUNC-012: the form needs a logged-in user."""
    assert client.get(FORM_URL).status_code == 302


def test_user_without_request_role_gets_403(client, db, vies):
    """REQ-FUNC-012: only Request Users may start a check, also through the form."""
    client = login(client, is_review_user=True)
    assert client.get(FORM_URL).status_code == 403
    assert client.post(FORM_URL, VALID_INPUT).status_code == 403
    assert not CheckRequest.objects.exists()


def test_optional_fields_are_marked(client, db):
    """REQ-FUNC-030, REQ-INT-004: every field except the VAT number carries a star, a legend explains it,
    and screen readers hear "(optional)" instead of the star (SCRUM-106)."""
    login(client, is_request_user=True)
    page = client.get(FORM_URL).content.decode()
    assert "Fields marked with * are optional." in page
    assert page.count('class="optional" aria-hidden="true">*</span>') == 4
    assert page.count('class="visually-hidden"> (optional)</span>') == 4
    vat_label = page.split('<label for="vatNumber">')[1].split("</label>")[0]
    assert "optional" not in vat_label
    german = client.get(FORM_URL, HTTP_ACCEPT_LANGUAGE="de").content.decode()
    assert "Mit * markierte Felder sind optional." in german
