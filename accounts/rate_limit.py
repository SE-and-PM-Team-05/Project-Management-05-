"""At most RATE_LIMIT check requests per user and minute, across all tokens and the web form (REQ-SEC-003, SCRUM-94).

The count lives on the user's row. One UPDATE either adds 1, starts a new window at 1, or (over the limit)
changes nothing, so check requests that arrive at the same time are each counted exactly once: PostgreSQL makes
simultaneous UPDATEs of one row wait for each other (the same approach as the login counter, SCRUM-54).
A window starts with the first check after the previous one ended (a fixed window, as the SRS describes it).
An accepted check counts even if it then fails on our side; only refused and invalid requests are free.
"""

import math
from dataclasses import dataclass
from datetime import timedelta

from django.db.models import Case, F, Q, Value, When
from django.utils import timezone

from .models import User

RATE_LIMIT = 30
RATE_WINDOW = timedelta(minutes=1)


@dataclass(frozen=True)
class Quota:
    """The user's rate-limit state after this request, for the response headers or the form message."""

    allowed: bool
    limit: int
    remaining: int
    reset_seconds: int  # until the current window ends; also the Retry-After value of a 429


def count_check(user):
    """Count one check request for `user` if they are under the limit; a refused request is not counted."""
    now = timezone.now()
    expired = Q(check_window_started_at__isnull=True) | Q(check_window_started_at__lte=now - RATE_WINDOW)
    counted = (
        User.objects.filter(pk=user.pk)
        .filter(expired | Q(check_window_count__lt=RATE_LIMIT))
        .update(
            check_window_started_at=Case(When(expired, then=Value(now)), default=F("check_window_started_at")),
            check_window_count=Case(When(expired, then=Value(1)), default=F("check_window_count") + 1),
        )
    )
    started, count = User.objects.filter(pk=user.pk).values_list("check_window_started_at", "check_window_count").get()
    seconds_left = (started + RATE_WINDOW - now).total_seconds()
    return Quota(
        allowed=counted == 1,
        limit=RATE_LIMIT,
        remaining=max(0, RATE_LIMIT - count),
        # The re-read can see a window a parallel request has just started, so keep it within one window.
        reset_seconds=min(int(RATE_WINDOW.total_seconds()), max(1, math.ceil(seconds_left))),
    )
