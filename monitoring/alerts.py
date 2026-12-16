"""Notify the team by email when something needs attention (REQ-OBS-003).

Two triggers:
- a list sync fails twice in a row (checks/sync.py calls `notify` after each failed run);
- more than 5 % of the requests of the last 15 minutes ended with a 5xx status, counted once the window holds at
  least 20 requests (`record_response`, called for every request by monitoring.middleware.RequestLogMiddleware).

Every alert is also written to the log at level ERROR and stored as an Alert row, which keeps the same alert from
going out more than once per period, also when several app processes notice it at the same time.
"""

import logging
import threading
import time
from datetime import UTC, datetime, timedelta

from django.conf import settings
from django.core.mail import send_mail
from django.db import DatabaseError
from django.utils import timezone

from .logs import request_id_var
from .models import Alert

logger = logging.getLogger(__name__)

ERROR_RATE = "error_rate"
ERROR_RATE_THRESHOLD = 0.05  # more than 5 % (REQ-OBS-003)
ERROR_RATE_WINDOW = timedelta(minutes=15)
# Below this many requests in the window a single 5xx would already be "more than 5 %" (1 of 1 at night), so the
# share is only judged from 20 requests on (review of SCRUM-37).
ERROR_RATE_MIN_REQUESTS = 20
# The same alert goes out at most once per period; a failing sync (daily) at most once per day.
DEFAULT_PERIOD = timedelta(hours=1)


def notify(kind, subject, body, period=DEFAULT_PERIOD, now=None):
    """Log the alert and email it to settings.ALERT_EMAILS, unless an alert of this kind already went out in the
    current period. Returns True if this call raised the alert. Never raises: an alert must not break its caller."""
    now = now or timezone.now()
    window_start = _start_of_period(now, period)
    try:
        _, created = Alert.objects.get_or_create(
            kind=kind,
            window_start=window_start,
            defaults={"sent_at": now, "subject": subject[:200], "body": body},
        )
    except DatabaseError:
        # The database may be the very problem; then each process remembers what it already sent.
        created = _claim_in_process(kind, window_start)
    if not created:
        return False
    logger.error("Alert: %s", subject, extra={"alert": kind})
    recipients = settings.ALERT_EMAILS
    if not recipients:
        logger.warning("ALERT_EMAILS is not set, so the alert was only logged", extra={"alert": kind})
        return True
    try:
        send_mail(f"[BizPartnerCheck] {subject}", body, None, recipients)
    except Exception:
        logger.exception("Sending the alert email failed", extra={"alert": kind})
    return True


def _start_of_period(now, period):
    seconds = now.timestamp()
    return datetime.fromtimestamp(seconds - seconds % period.total_seconds(), UTC)


_claimed = set()
_claimed_lock = threading.Lock()


def _claim_in_process(kind, window_start):
    with _claimed_lock:
        if (kind, window_start) in _claimed:
            return False
        _claimed.add((kind, window_start))
        return True


# --- 5xx rate (REQ-OBS-003) ---


class ErrorRateWindow:
    """Requests and 5xx answers per minute of the last 15 minutes, as counted by this app process.

    Kept in memory, so counting costs no database write and keeps working when the database is down, which is when
    5xx answers are most likely. Each process judges the requests it served; with several processes the rate is the
    same on average, and the Alert row keeps them from all sending the same email.
    """

    def __init__(self, window=ERROR_RATE_WINDOW):
        self.minutes = int(window.total_seconds() // 60)
        self.buckets = {}  # minute number -> [requests, 5xx answers]
        self.lock = threading.Lock()

    def add(self, server_error, now):
        """Count one answer; returns (requests, 5xx answers) of the window including it."""
        minute = int(now // 60)
        with self.lock:
            bucket = self.buckets.setdefault(minute, [0, 0])
            bucket[0] += 1
            bucket[1] += int(server_error)
            for old in [m for m in self.buckets if m <= minute - self.minutes]:
                del self.buckets[old]
            return sum(b[0] for b in self.buckets.values()), sum(b[1] for b in self.buckets.values())

    def clear(self):
        with self.lock:
            self.buckets.clear()


error_rate_window = ErrorRateWindow()


def record_response(status_code, now=None):
    """Count one answer and raise the alert if, with at least 20 requests in the last 15 minutes, more than 5 % of
    them were 5xx. Never raises."""
    try:
        server_error = status_code >= 500
        total, errors = error_rate_window.add(server_error, time.time() if now is None else now)
        # Only a new 5xx can push the rate over the threshold, so nothing more happens for other answers.
        if server_error and total >= ERROR_RATE_MIN_REQUESTS and errors > total * ERROR_RATE_THRESHOLD:
            notify(
                ERROR_RATE,
                f"{errors} of {total} requests ended with 5xx in the last 15 minutes",
                (
                    f"In the last 15 minutes, {errors} of the {total} requests one app process served ended with a "
                    f"server error (5xx), which is {errors / total:.0%}; the alert threshold is "
                    f"{ERROR_RATE_THRESHOLD:.0%} (REQ-OBS-003).\n\n"
                    f"Request ID of the latest one: {request_id_var.get() or '-'}\n"
                    "Search the app log for that ID or for level ERROR; check /api/v1/health for the database.\n"
                    "This alert is sent at most once per hour."
                ),
            )
    except Exception:
        logger.exception("Counting the response for the error-rate alert failed")
