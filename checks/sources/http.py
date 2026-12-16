"""HTTP calls to a source within its time budget, with one retry (REQ-INT-013, REQ-REL-003).

Shared by all adapters that call a web service, so every source retries the same way. Plain Python
without Django (REQ-MAINT-003).
"""

import logging
import time

import requests

from ..results import utc_now

logger = logging.getLogger(__name__)


class SourceUnavailable(Exception):
    """The source gave no usable answer; `code` is a short, language-neutral reason, e.g. "TIMEOUT"."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


# Share of the time left that the first attempt may use, so a retry still fits when it stalls (SCRUM-105).
FIRST_ATTEMPT_SHARE = 0.5
# Seconds kept free after the last attempt, so a source that fails both attempts can still return its error
# code before the runner stops waiting for it (REQ-REL-001). At most a tenth of the time left.
RESULT_MARGIN = 0.25


def attempt_timeout(deadline, attempt):
    """Seconds attempt 1 or 2 may wait before `deadline`, a time.monotonic() value; None when no time is left.

    The first attempt gets only part of the time left, so a stalled first attempt still leaves time for the
    retry (REQ-REL-003); the retry gets the rest. Both stay within the budget (REQ-INT-013) and end shortly
    before it, so the adapter can still report why it failed.
    """
    remaining = deadline - time.monotonic()
    usable = remaining - min(RESULT_MARGIN, remaining / 10)
    if usable <= 0:
        return None
    return usable * FIRST_ATTEMPT_SHARE if attempt == 1 else usable


def post_within_budget(url, deadline, source="source", is_final=None, before_retry=None, **kwargs):
    """POST to `url` and return (response, UTC time of the attempt that answered).

    A transient error (network error, timeout, HTTP 5xx) is retried once if time is left before
    `deadline`, a time.monotonic() value (REQ-REL-003). The first attempt gets only half of the time left, so
    a retry still fits when it stalls, and both attempts together stay within the budget (REQ-INT-013); see
    attempt_timeout. Any answer below HTTP 500 is returned for
    the adapter to read; raises SourceUnavailable when none arrives in time. `is_final(response)` can mark a
    5xx answer that asking again won't change (a SOAP 1.1 fault); it is returned too, not retried.

    `before_retry()` is called before the second attempt; if it returns False there is no retry (GISA uses it to
    count the retry against its quota, SCRUM-100). `kwargs` go to requests.post (json=, data=, headers=); `source`
    names the source in the log.
    """
    error = "TIMEOUT"
    for attempt in (1, 2):
        timeout = attempt_timeout(deadline, attempt)
        if timeout is None or (attempt == 2 and before_retry is not None and not before_retry()):
            break
        queried_at = utc_now()
        started = time.monotonic()
        try:
            response = requests.post(url, timeout=timeout, **kwargs)
        except requests.Timeout:
            error = "TIMEOUT"
        except requests.RequestException:
            error = "NETWORK_ERROR"
        else:
            if response.status_code < 500 or (is_final and is_final(response)):
                # Logged so the live answer times show whether the split budget fits each source (SCRUM-105).
                logger.info("%s attempt %s answered in %.2f s", source, attempt, time.monotonic() - started)
                return response, queried_at
            error = f"HTTP_{response.status_code}"
        logger.warning("%s attempt %s failed after %.2f s: %s", source, attempt, time.monotonic() - started, error)
    raise SourceUnavailable(error)
