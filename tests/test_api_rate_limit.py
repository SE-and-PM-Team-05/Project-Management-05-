"""SCRUM-94: at most 30 check requests per user and minute, across all tokens and the web form (REQ-SEC-003).

The 31st check within a minute gets 429 with Retry-After (API) or a message on the form; the remaining quota is in
the X-RateLimit-* headers; a refused check is not run, not stored and not counted. VIES and HFU are always mocked.
"""

import json
import threading
from collections import Counter
from datetime import timedelta
from unittest import mock

import pytest
from django.db import connection
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from accounts.models import ApiToken, Organization, User
from accounts.rate_limit import RATE_LIMIT, count_check
from checks.models import CheckRequest

CHECKS_URL = "/api/v1/checks"
TOKENS_URL = "/api/v1/tokens"
VALID_INPUT = {"vatNumber": "ATU12345678", "companyName": "Muster Bau GmbH"}


@pytest.fixture
def vies():
    answer = mock.Mock(status_code=200)
    answer.json.return_value = {
        "countryCode": "AT",
        "vatNumber": "U12345678",
        "requestDate": "2026-11-16T09:00:00.000Z",
        "valid": True,
        "requestIdentifier": "",
        "name": "MUSTER BAU GMBH",
        "address": "HAUPTSTRASSE 1, 3500 KREMS",
    }
    with mock.patch("checks.sources.http.requests.post", return_value=answer) as post:
        yield post


@pytest.fixture(autouse=True)
def hfu():
    """The HFU service is never called for real either; the partner is not on the list."""
    with mock.patch("checks.sources.hfu.query_hfu", return_value={"dienstgeber": False, "epu": False}) as query:
        yield query


def make_user(email):
    org = Organization.objects.create(
        name="Beispiel Bau GmbH", address="Hauptstraße 1", vat_number="ATU99999999", terms_accepted_at=timezone.now()
    )
    return User.objects.create_user(email=email, password="x", organization=org, is_request_user=True)


@pytest.fixture
def anna(db):
    return make_user("anna@beispielbau.at")


@pytest.fixture
def anna_token(anna):
    return ApiToken.issue(anna, "ERP prod", created_by=anna)


@pytest.fixture
def api():
    return Client(enforce_csrf_checks=True)


def bearer(value):
    return {"Authorization": f"Bearer {value}"}


def start_check(client, value):
    return client.post(CHECKS_URL, json.dumps(VALID_INPUT), content_type="application/json", headers=bearer(value))


def use_up(user, seconds_ago=0, count=RATE_LIMIT):
    """Put the user at `count` checks in a window that started `seconds_ago` seconds ago."""
    User.objects.filter(pk=user.pk).update(
        check_window_started_at=timezone.now() - timedelta(seconds=seconds_ago), check_window_count=count
    )


def test_limit_is_30_per_minute():
    """REQ-SEC-003: 30 check requests per user and minute."""
    assert RATE_LIMIT == 30


def test_31st_check_within_a_minute_gets_429_with_retry_after(api, vies, anna, anna_token):
    """REQ-SEC-003: the 30th check passes with 0 left, the 31st is refused with Retry-After."""
    _, value = anna_token
    use_up(anna, count=RATE_LIMIT - 1)

    response = start_check(api, value)
    assert response.status_code == 200
    assert response["X-RateLimit-Remaining"] == "0"

    response = start_check(api, value)
    assert response.status_code == 429
    assert response.json()["error"]["code"] == "RATE_LIMIT_EXCEEDED"
    assert 1 <= int(response["Retry-After"]) <= 60
    assert response["X-RateLimit-Limit"] == "30"
    assert response["X-RateLimit-Remaining"] == "0"


def test_quota_headers_on_every_check(api, vies, anna_token):
    """REQ-SEC-003: the remaining quota is in the response headers."""
    _, value = anna_token

    response = start_check(api, value)

    assert response.status_code == 200
    assert response["X-RateLimit-Limit"] == "30"
    assert response["X-RateLimit-Remaining"] == "29"
    assert 1 <= int(response["X-RateLimit-Reset"]) <= 60
    assert "Retry-After" not in response


def test_refused_check_is_not_run_not_stored_and_not_counted(api, vies, anna, anna_token):
    """REQ-SEC-003: a refused check runs nothing, stores nothing and doesn't use up the quota (UC-04 2b)."""
    _, value = anna_token
    use_up(anna)
    before = User.objects.values_list("check_window_started_at", "check_window_count").get(pk=anna.pk)

    for _ in range(3):
        assert start_check(api, value).status_code == 429

    vies.assert_not_called()
    assert not CheckRequest.objects.exists()
    assert User.objects.values_list("check_window_started_at", "check_window_count").get(pk=anna.pk) == before


def test_retry_after_counts_down_to_the_end_of_the_window(api, anna, anna_token):
    """REQ-SEC-003: Retry-After is the time left in the current minute."""
    _, value = anna_token
    use_up(anna, seconds_ago=50)

    response = start_check(api, value)

    assert response.status_code == 429
    assert 8 <= int(response["Retry-After"]) <= 10
    assert response["Retry-After"] == response["X-RateLimit-Reset"]


def test_new_window_starts_after_a_minute(api, vies, anna, anna_token):
    """REQ-SEC-003: after a minute the user has the full quota again."""
    _, value = anna_token
    use_up(anna, seconds_ago=61)

    response = start_check(api, value)

    assert response.status_code == 200
    assert response["X-RateLimit-Remaining"] == "29"


def test_window_ends_exactly_after_60_seconds(api, vies, anna, anna_token):
    """REQ-SEC-003: a full window that started exactly a minute ago is over."""
    _, value = anna_token
    use_up(anna, seconds_ago=60)

    assert start_check(api, value).status_code == 200


def test_limit_is_shared_by_all_tokens_of_a_user(api, vies, anna, anna_token):
    """REQ-SEC-003: a second token doesn't give the user a second quota."""
    _, value = anna_token
    _, other_value = ApiToken.issue(anna, "Second system", created_by=anna)
    use_up(anna, count=RATE_LIMIT - 1)

    assert start_check(api, value).status_code == 200
    response = start_check(api, other_value)

    assert response.status_code == 429


def test_each_user_has_their_own_quota(api, vies, anna, anna_token):
    """REQ-SEC-003: one user at the limit doesn't block another."""
    use_up(anna)
    ben = make_user("ben@beispielbau.at")
    _, ben_value = ApiToken.issue(ben, "ERP", created_by=ben)

    response = start_check(api, ben_value)

    assert response.status_code == 200
    assert response["X-RateLimit-Remaining"] == "29"


def test_api_and_web_form_share_the_quota(client, vies, anna, anna_token):
    """REQ-SEC-003: API and web-form checks count together; the form explains a refusal and stores nothing."""
    _, value = anna_token
    use_up(anna, count=RATE_LIMIT - 1)
    assert start_check(Client(), value).status_code == 200

    client.force_login(anna)
    response = client.post(reverse("check_form"), VALID_INPUT)

    assert response.status_code == 429
    assert 1 <= int(response["Retry-After"]) <= 60
    page = response.content.decode()
    assert "already started 30 checks" in page and "Nothing was checked" in page
    assert CheckRequest.objects.count() == 1


def test_web_session_api_calls_count_too(client, vies, anna):
    """REQ-SEC-003: API calls with a web session are limited like token calls."""
    client.force_login(anna)
    use_up(anna)

    response = client.post(CHECKS_URL, json.dumps(VALID_INPUT), content_type="application/json")

    assert response.status_code == 429


def test_invalid_input_is_not_counted(api, vies, anna, anna_token):
    """REQ-SEC-003, REQ-FUNC-030: a rejected input uses up nothing, so a typo doesn't cost a check."""
    _, value = anna_token
    bad = {"vatNumber": "ATU1"}

    response = api.post(CHECKS_URL, json.dumps(bad), content_type="application/json", headers=bearer(value))

    assert response.status_code == 400
    assert User.objects.get(pk=anna.pk).check_window_count == 0


def test_other_api_calls_are_not_limited(api, anna, anna_token):
    """REQ-SEC-003: only check requests count; listing tokens works at the limit and has no quota headers."""
    _, value = anna_token
    use_up(anna)

    response = api.get(TOKENS_URL, headers=bearer(value))

    assert response.status_code == 200
    assert "X-RateLimit-Remaining" not in response


def test_invalid_token_is_401_not_429(api, anna, anna_token):
    """REQ-SEC-003, REQ-INT-011: an unusable token is refused before the limit applies."""
    token, value = anna_token
    use_up(anna)
    token.revoke()

    response = start_check(api, value)

    assert response.status_code == 401
    assert "X-RateLimit-Remaining" not in response


@pytest.mark.django_db(transaction=True)
def test_limit_holds_under_parallel_checks():
    """REQ-SEC-003: 40 checks counted from 10 threads at once: exactly 30 are allowed.

    Each thread has its own database connection, like separate gunicorn workers, so this shows that the single
    UPDATE in accounts.rate_limit counts every request exactly once. transaction=True lets the threads see the user.
    """
    user = make_user("anna@beispielbau.at")
    threads, calls_per_thread = 10, 4
    start_together = threading.Barrier(threads, timeout=30)
    allowed, errors = [], []
    record = threading.Lock()

    def count():
        try:
            start_together.wait()
            for _ in range(calls_per_thread):
                result = count_check(user).allowed
                with record:
                    allowed.append(result)
        except Exception as error:  # Reported below; an exception inside a thread would otherwise be lost.
            with record:
                errors.append(repr(error))
        finally:
            connection.close()

    workers = [threading.Thread(target=count) for _ in range(threads)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(timeout=60)

    assert not errors
    assert Counter(allowed) == {True: RATE_LIMIT, False: threads * calls_per_thread - RATE_LIMIT}
    assert User.objects.get(pk=user.pk).check_window_count == RATE_LIMIT
