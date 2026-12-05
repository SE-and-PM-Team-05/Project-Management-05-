"""Runs all registered source adapters for one partner, in parallel and within the time budget.

Only knows the SourceAdapter interface, so adding or changing a source never touches this module
(REQ-MAINT-003).
"""

import contextvars
import logging
import time
from concurrent.futures import ThreadPoolExecutor, wait

from .results import NOT_APPLICABLE, SOURCE_UNAVAILABLE, UNKNOWN, CheckResult, utc_now
from .sources import ADAPTERS

logger = logging.getLogger(__name__)

# Maximum seconds per source and check request, including one retry (REQ-INT-013, REQ-REL-003).
SOURCE_TIME_BUDGET = 8.0


def run_checks(partner, adapters=None):
    """Return the results of all checks, in registry order.

    Sources run in parallel and independently (REQ-FUNC-039): a source that fails, raises or is still
    running when the budget is over only turns its own checks into UNKNOWN / SOURCE_UNAVAILABLE
    (REQ-REL-001), and the caller always gets an answer within the budget.
    """
    adapters = ADAPTERS if adapters is None else adapters
    deadline = time.monotonic() + SOURCE_TIME_BUDGET
    started_at = utc_now()

    applicable = [a for a in adapters if a.applies_to(partner)]
    executor = ThreadPoolExecutor(max_workers=max(len(applicable), 1), thread_name_prefix="source")
    # Each thread gets a copy of the caller's context, so the request ID reaches the sources' log lines (REQ-OBS-001).
    futures = {
        adapter: executor.submit(contextvars.copy_context().run, adapter.run, partner, deadline)
        for adapter in applicable
    }
    wait(futures.values(), timeout=max(deadline - time.monotonic(), 0))
    # Don't wait for a source that overran its budget; its thread ends on its own.
    executor.shutdown(wait=False, cancel_futures=True)

    results = []
    for adapter in adapters:
        future = futures.get(adapter)
        if future is None:
            results += [CheckResult(name, NOT_APPLICABLE, adapter.source) for name in adapter.checks]
        elif future.done() and future.exception() is None:
            results += _checked(adapter, future.result(), started_at)
        else:
            if future.done():
                logger.error("Source %s failed", adapter.source, exc_info=future.exception())
                error = "ADAPTER_ERROR"
            else:
                logger.warning("Source %s exceeded the %s s budget", adapter.source, SOURCE_TIME_BUDGET)
                error = "TIMEOUT"
            results += _unavailable(adapter, started_at, error)
    return results


def _unavailable(adapter, started_at, error=None):
    """UNKNOWN / SOURCE_UNAVAILABLE for every check of an adapter that failed or overran its budget.

    Built here and not by the adapter: no adapter code may run on the failure path, so a faulty or
    differently written adapter can never turn its own failure into an error of the whole request.
    `error` goes into the details like an adapter's own error code ("TIMEOUT" or "ADAPTER_ERROR"), so the
    health endpoint counts a budget overrun as a timeout (REQ-OBS-002).
    """
    details = {"error": error} if error else {}
    return [
        CheckResult(name, UNKNOWN, adapter.source, started_at, reason=SOURCE_UNAVAILABLE, details=details)
        for name in adapter.checks
    ]


def _checked(adapter, returned, started_at):
    """Hold an adapter to its declared checks (REQ-MAINT-003), so a faulty adapter can't touch the others.

    Returns exactly one result per name in `adapter.checks`, in that order: a result for a check the adapter
    did not declare, or with another source name, is dropped, and a declared check without a result becomes
    UNKNOWN / SOURCE_UNAVAILABLE.
    """
    by_check = {}
    for result in returned or ():
        if not (isinstance(result, CheckResult) and result.check in adapter.checks and result.source == adapter.source):
            logger.error("Source %s returned a result it does not own: %r", adapter.source, result)
        elif result.check in by_check:
            logger.error("Source %s returned %s twice; keeping the first", adapter.source, result.check)
        else:
            by_check[result.check] = result
    missing = [name for name in adapter.checks if name not in by_check]
    if missing:
        logger.error("Source %s returned no result for %s", adapter.source, ", ".join(missing))
    return [by_check.get(fallback.check, fallback) for fallback in _unavailable(adapter, started_at)]
