"""Runs all registered source adapters for one partner, in parallel where they can, each within its time budget.

Only knows the SourceAdapter interface, so adding or changing a source never touches this module
(REQ-MAINT-003). An adapter that needs another source's result names that source in `depends_on` and
starts once it has answered, failed or run out of time; what the earlier source found reaches it through
`pass_on` (SCRUM-96). All others start at once.
"""

import contextvars
import dataclasses
import logging
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

from .results import NOT_APPLICABLE, PASSED_ON, SOURCE_UNAVAILABLE, UNKNOWN, CheckResult, utc_now
from .sources import ADAPTERS

logger = logging.getLogger(__name__)

# Maximum seconds per source and check request, including one retry (REQ-INT-013, REQ-REL-003).
SOURCE_TIME_BUDGET = 8.0
# A source run without a budget (`without_budget`, e.g. GISA for the web form) still stops after this long, so a
# source that hangs can't hold the request past gunicorn's 120 s timeout (VIES 8 s + Firmenbuch 8 s + this).
# Reading 55 licenses 5 at a time takes about 10 s, so a working source never gets near it (SCRUM-100).
UNBUDGETED_LIMIT = 100.0


def run_checks(partner, adapters=None, without_budget=()):
    """Return the results of all checks, in registry order.

    Sources run in parallel unless one depends on another (REQ-FUNC-039): VIES first, then the Firmenbuch,
    then BMF and GISA, while HFU runs alongside. Each source has its own budget from the moment it starts. A
    source that fails, raises or is still running when its budget is over only turns its own checks into
    UNKNOWN / SOURCE_UNAVAILABLE (REQ-REL-001), and the sources that depend on it still run with the data
    they have.

    Sources named in `without_budget` get no time budget, only the UNBUDGETED_LIMIT guard: checks from the web
    form pass ("GISA",), so every license can be read (REQ-INT-013, REQ-FUNC-036).
    """
    adapters = ADAPTERS if adapters is None else adapters
    started_at = utc_now()

    applicable = [a for a in adapters if a.applies_to(partner)]
    sources = {a.source for a in applicable}
    # Waiting only makes sense for a source that runs at all.
    needs = {a: {s for s in a.depends_on if s in sources} for a in applicable}
    waiting = list(applicable)
    running = {}  # adapter -> (future, deadline)
    ended = set()  # sources that answered, failed or ran out of time
    outcome = {}  # adapter -> its checked results, or the error code ("TIMEOUT", "ADAPTER_ERROR") if it had none
    passed = {}  # source -> Partner fields it passes on

    executor = ThreadPoolExecutor(max_workers=max(len(applicable), 1), thread_name_prefix="source")
    try:
        while waiting or running:
            for adapter in [a for a in waiting if needs[a] <= ended]:
                waiting.remove(adapter)
                given = {}
                for source in sorted(needs[adapter]):
                    given |= passed.get(source, {})
                budget = UNBUDGETED_LIMIT if adapter.source in without_budget else SOURCE_TIME_BUDGET
                deadline = time.monotonic() + budget
                # Each thread gets a copy of the caller's context, so the request ID reaches the sources' log lines
                # (REQ-OBS-001).
                future = executor.submit(
                    contextvars.copy_context().run, adapter.run, dataclasses.replace(partner, **given), deadline
                )
                running[adapter] = (future, deadline)
            if not running:
                break  # only possible with a dependency cycle, which the registry rejects
            next_deadline = min(deadline for _, deadline in running.values())
            wait(
                [future for future, _ in running.values()],
                timeout=max(next_deadline - time.monotonic(), 0),
                return_when=FIRST_COMPLETED,
            )
            for adapter, (future, deadline) in list(running.items()):
                if not future.done() and time.monotonic() < deadline:
                    continue
                del running[adapter]
                ended.add(adapter.source)
                outcome[adapter] = _finished(adapter, future, started_at)
                if not isinstance(outcome[adapter], str):
                    passed[adapter.source] = _passed_on(adapter, outcome[adapter])
    finally:
        # Don't wait for a source that overran its budget; its thread ends on its own.
        executor.shutdown(wait=False, cancel_futures=True)

    results = []
    for adapter in adapters:
        if adapter not in outcome:
            results += [CheckResult(name, NOT_APPLICABLE, adapter.source) for name in adapter.checks]
        else:
            found = outcome[adapter]
            results += _unavailable(adapter, started_at, found) if isinstance(found, str) else found
    return results


def _finished(adapter, future, started_at):
    """The checked results of an adapter that answered; its error code if it raised ("ADAPTER_ERROR") or overran its
    budget ("TIMEOUT")."""
    if future.done() and future.exception() is None:
        return _checked(adapter, future.result(), started_at)
    if future.done():
        logger.error("Source %s failed", adapter.source, exc_info=future.exception())
        return "ADAPTER_ERROR"
    logger.warning("Source %s exceeded its time budget", adapter.source)
    return "TIMEOUT"


def _passed_on(adapter, results):
    """The Partner fields an adapter passes on; a fault here costs only that, never the request."""
    try:
        given = adapter.pass_on(results) or {}
        # Only the fields meant for it, so an adapter can never overwrite the caller's input.
        return {key: value for key, value in given.items() if key in PASSED_ON and isinstance(value, str) and value}
    except Exception:
        logger.exception("Source %s could not pass on its result", adapter.source)
        return {}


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
