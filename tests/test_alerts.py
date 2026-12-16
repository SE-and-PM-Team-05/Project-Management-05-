"""The team is notified of two failed syncs in a row and of more than 5 % 5xx in 15 minutes (REQ-OBS-003)."""

from datetime import UTC, datetime, timedelta
from unittest import mock

import pytest
from django.core import mail
from django.db import DatabaseError

from checks.models import SyncLog
from checks.sync import sync_bmf
from monitoring import alerts
from monitoring.models import Alert

TEAM = ["team@example.com", "ops@example.com"]
T0 = 1_800_000_000.0  # a fixed moment, in seconds


def broken_feed():
    return b"not a feed"


@pytest.fixture
def team(settings):
    settings.ALERT_EMAILS = TEAM


# --- Sync (REQ-OBS-003, REQ-FUNC-072) ---


@pytest.mark.django_db
def test_second_failed_sync_in_a_row_notifies_the_team(team):
    """REQ-OBS-003: one failure is no alert; the second in a row sends one email to everyone in ALERT_EMAILS."""
    sync_bmf(download=broken_feed)
    assert mail.outbox == []

    sync_bmf(download=broken_feed)

    assert len(mail.outbox) == 1
    email = mail.outbox[0]
    assert email.to == TEAM
    assert email.subject == "[BizPartnerCheck] BMF sync failed twice in a row"
    assert "INVALID_XML" in email.body
    assert "Last successful sync: never" in email.body
    assert Alert.objects.get().kind == "sync_failed:BMF"


@pytest.mark.django_db
def test_a_success_in_between_resets_the_count(team):
    """REQ-OBS-003: failed, succeeded, failed is not two in a row."""
    sync_bmf(download=broken_feed)
    now = datetime.now(UTC)
    SyncLog.objects.create(source="BMF", start_time=now, end_time=now, outcome="success", number_of_entries=10)

    sync_bmf(download=broken_feed)

    assert mail.outbox == []


@pytest.mark.django_db
def test_a_sync_that_keeps_failing_alerts_once_a_day(team):
    """REQ-OBS-003: a third and fourth failure on the same day add no email; the next day reminds again."""
    for _ in range(4):
        sync_bmf(download=broken_feed)
    assert len(mail.outbox) == 1

    tomorrow = datetime.now(UTC) + timedelta(days=1)
    assert alerts.notify("sync_failed:BMF", "BMF sync failed twice in a row", "…", timedelta(days=1), tomorrow)
    assert len(mail.outbox) == 2


@pytest.mark.django_db
def test_without_recipients_the_alert_is_logged_and_stored(caplog):
    """REQ-OBS-003: until ALERT_EMAILS is set, the alert still shows in the log and under /admin/ → Alerts."""
    sync_bmf(download=broken_feed)
    sync_bmf(download=broken_feed)
    assert mail.outbox == []
    assert Alert.objects.filter(kind="sync_failed:BMF").exists()
    assert "Alert: BMF sync failed twice in a row" in caplog.text


@pytest.mark.django_db
def test_a_broken_alert_never_breaks_the_sync(team):
    """REQ-OBS-003, REQ-FUNC-072: the failed run is logged even if sending the alert fails."""
    with mock.patch("monitoring.alerts.send_mail", side_effect=OSError("SMTP down")):
        sync_bmf(download=broken_feed)
        log = sync_bmf(download=broken_feed)
    assert log.outcome == "failed"
    assert SyncLog.objects.filter(outcome="failed").count() == 2


# --- 5xx share of the last 15 minutes (REQ-OBS-003) ---


def answer(status, count, at=T0):
    for _ in range(count):
        alerts.record_response(status, now=at)


@pytest.mark.django_db
def test_more_than_5_percent_server_errors_notify_the_team_once(team):
    """REQ-OBS-003: 5 of 100 is exactly 5 % and no alert; the 6th error (6 of 101) is above 5 %: one email, and no
    second one within the hour. The share is checked at every 5xx, counting the requests up to that moment."""
    answer(200, 95)
    answer(500, 5)
    assert mail.outbox == []

    answer(500, 1)

    assert len(mail.outbox) == 1
    assert mail.outbox[0].subject == "[BizPartnerCheck] 6 of 101 requests ended with 5xx in the last 15 minutes"
    assert mail.outbox[0].to == TEAM

    answer(503, 5)
    assert len(mail.outbox) == 1
    assert Alert.objects.get().kind == "error_rate"


@pytest.mark.django_db
def test_exactly_5_percent_is_no_alert(team):
    """REQ-OBS-003: the threshold is "more than 5 %"."""
    answer(200, 95)
    answer(500, 5)
    assert mail.outbox == []


@pytest.mark.django_db
def test_too_few_requests_are_no_alert(team):
    """REQ-OBS-003: a single 5xx at night (1 of 1, 100 %) is not a trend; the share counts from 20 requests on."""
    answer(500, 19)
    assert mail.outbox == []

    answer(500, 1)  # the 20th request
    assert len(mail.outbox) == 1


@pytest.mark.django_db
def test_client_errors_and_429_do_not_count(team):
    """REQ-OBS-003: only 5xx are server errors; refused (429) or invalid (400) requests are normal."""
    answer(429, 50)
    answer(400, 50)
    answer(200, 1)
    assert mail.outbox == []


@pytest.mark.django_db
def test_errors_older_than_15_minutes_are_forgotten(team):
    """REQ-OBS-003: the window slides; a burst of errors 16 minutes ago doesn't count any more."""
    answer(500, 20, at=T0)  # 20 of 20 = 100 %: this alerts
    mail.outbox.clear()
    Alert.objects.all().delete()

    later = T0 + 16 * 60
    answer(200, 100, at=later)
    answer(500, 1, at=later)  # 1 of 101 in the window

    assert mail.outbox == []


@pytest.mark.django_db
def test_the_alert_goes_out_when_the_database_is_down(team):
    """REQ-OBS-003: database errors are the likeliest cause of 5xx, and then the Alert row can't be written; each
    process remembers what it sent, so the team still gets exactly one email."""
    with mock.patch.object(Alert.objects, "get_or_create", side_effect=DatabaseError("connection refused")):
        answer(500, 25)
    assert len(mail.outbox) == 1


@pytest.mark.django_db
def test_the_middleware_counts_every_request_except_health_probes_and_static_files(client):
    """REQ-OBS-003: what the uptime monitor and WhiteNoise serve is not traffic of the service."""
    with mock.patch("monitoring.middleware.alerts.record_response") as record:
        client.get("/healthz")
        client.get("/static/missing.css")
        client.get("/does-not-exist/")
    assert [c.args for c in record.call_args_list] == [(404,)]


@pytest.mark.django_db
def test_a_500_from_a_view_reaches_the_counter(client, team):
    """REQ-OBS-003: an unexpected error in a view ends as a 500 that the middleware counts."""
    with (
        mock.patch("checks.views._create_check", side_effect=RuntimeError("bug")),
        mock.patch("monitoring.middleware.alerts.record_response") as record,
    ):
        response = client.post("/api/v1/checks", {}, content_type="application/json")
    assert response.status_code == 500
    record.assert_called_once_with(500)
