"""GET /api/v1/health: the status of the database and of each source (REQ-OBS-002, SRS 3.3 interface table).

Public, like the SRS lists it (REQ-INT-011): it shows only statuses and counts, nothing of any organization.

Sources are not called from here: a public endpoint that queried VIES or GISA on every call would spend our quota
and could be used to flood them. A source's status comes from what the checks of the last 24 hours got from it,
which are stored with every request anyway (CheckRequestResult), so the numbers are the same in every app process.
A list source (BMF) also reports its sync log (REQ-FUNC-072, REQ-FUNC-073).

`/healthz` stays the cheap liveness probe for Render and the uptime monitor: it doesn't touch the database, so it
doesn't keep Neon's free compute awake (docs/observability.md).
"""

import threading
import time
from datetime import timedelta

from django.conf import settings
from django.db import connection
from django.db.models import Count, Q
from django.http import JsonResponse
from django.views.decorators.http import require_safe

from checks import runner
from checks.models import CheckRequestResult, SyncLog
from checks.results import NOT_APPLICABLE, SOURCE_UNAVAILABLE, format_utc, utc_now
from checks.sources.bmf import STALE_AFTER

WINDOW = timedelta(hours=24)
# How long one app process reuses the source part of the answer; the database ping is always fresh.
CACHE_SECONDS = 30

# Status values. "down" is only ever the database: a source that fails turns its own checks UNKNOWN and the
# service keeps answering (REQ-REL-001), so it makes the whole service "degraded", not "down".
OK = "ok"
DEGRADED = "degraded"
DOWN = "down"
FAILING = "failing"  # the latest call of the last 24 h got no answer
NO_DATA = "no_data"  # no call in the last 24 h
NOT_CONFIGURED = "not_configured"  # the latest call found no API key (FIRMENBUCH_API_KEY, GISA_API_KEY)
STALE = "stale"  # list source whose last good sync is older than 48 h or missing (REQ-FUNC-073)


@require_safe
def health(request):
    database = database_status()
    if database["status"] == OK:
        sources = cached_source_statuses()
        degraded = any(source["status"] in (FAILING, NOT_CONFIGURED, STALE) for source in sources)
        status = DEGRADED if degraded else OK
    else:
        # Without the database there are no counts either; 503 lets the uptime monitor or a load balancer notice.
        sources, status = [], DOWN
    body = {"status": status, "checkedAt": format_utc(utc_now()), "database": database, "sources": sources}
    response = JsonResponse(body, status=503 if status == DOWN else 200)
    response["Cache-Control"] = "no-store"
    return response


def database_status():
    started = time.monotonic()
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
    except Exception as error:
        # The error type only: its text could contain the host name or user.
        return {"status": DOWN, "error": type(error).__name__}
    return {"status": OK, "responseTimeMs": round((time.monotonic() - started) * 1000)}


_cache = {"until": 0.0, "sources": None}
_cache_lock = threading.Lock()


def cached_source_statuses():
    seconds = getattr(settings, "HEALTH_CACHE_SECONDS", CACHE_SECONDS)
    with _cache_lock:
        if seconds and _cache["sources"] is not None and time.monotonic() < _cache["until"]:
            return _cache["sources"]
    sources = source_statuses()
    with _cache_lock:
        _cache.update(until=time.monotonic() + seconds, sources=sources)
    return sources


def source_statuses(now=None):
    """One entry per registered source, in registry order, with the counts of the last 24 hours.

    Each source is counted by the first check it declares, so a source with two checks (VIES, GISA) counts each call
    once. A call is a success when the source answered (any result except UNKNOWN / SOURCE_UNAVAILABLE), a timeout
    when the source or the runner gave up for time (`details.error` "TIMEOUT"), and otherwise an error; a missing
    API key is counted on its own. NOT_APPLICABLE means the source wasn't asked and isn't counted.
    """
    now = now or utc_now()
    since = now - WINDOW
    adapters = list(runner.ADAPTERS)
    first_check = {adapter.checks[0]: adapter for adapter in adapters}
    calls = CheckRequestResult.objects.filter(
        request__received_at__gte=since, check_name__in=list(first_check)
    ).exclude(result=NOT_APPLICABLE)
    unavailable = Q(reason=SOURCE_UNAVAILABLE)
    rows = (
        calls.order_by()
        .values("check_name")
        .annotate(
            calls=Count("id"),
            unavailable=Count("id", filter=unavailable),
            timeouts=Count("id", filter=unavailable & Q(details__error="TIMEOUT")),
            not_configured=Count("id", filter=unavailable & Q(details__error="NOT_CONFIGURED")),
        )
    )
    counts = {row["check_name"]: row for row in rows}
    statuses = []
    for check, adapter in first_check.items():
        row = counts.get(check, {"calls": 0, "unavailable": 0, "timeouts": 0, "not_configured": 0})
        latest = (
            calls.filter(check_name=check).select_related("request").order_by("-request__received_at").first()
            if row["calls"]
            else None
        )
        entry = {
            "source": adapter.source,
            "status": _call_status(latest),
            "lastCallAt": format_utc(latest.request.received_at) if latest else None,
            "last24h": {
                "calls": row["calls"],
                "successes": row["calls"] - row["unavailable"],
                "timeouts": row["timeouts"],
                "errors": row["unavailable"] - row["timeouts"] - row["not_configured"],
                "notConfigured": row["not_configured"],
            },
        }
        sync = sync_status(adapter.source, now)
        if sync is not None:
            entry["sync"] = sync
            if sync["stale"]:
                entry["status"] = STALE
        statuses.append(entry)
    return statuses


def _call_status(latest):
    if latest is None:
        return NO_DATA
    if latest.reason != SOURCE_UNAVAILABLE:
        return OK
    if (latest.details or {}).get("error") == "NOT_CONFIGURED":
        return NOT_CONFIGURED
    return FAILING


def sync_status(source, now):
    """The sync log of a list source, or None for a source that isn't synced (REQ-FUNC-072, REQ-FUNC-073)."""
    if source not in dict(SyncLog._meta.get_field("source").flatchoices):
        return None
    runs = list(SyncLog.objects.filter(source=source).order_by("-start_time", "-id")[:10])
    last_success = SyncLog.last_success(source)
    consecutive_failures = 0
    for run in runs:
        if run.outcome != SyncLog.OUTCOME_FAILED:
            break
        consecutive_failures += 1
    return {
        "lastRunAt": format_utc(runs[0].end_time) if runs else None,
        "lastOutcome": runs[0].outcome if runs else None,
        "lastSuccessAt": format_utc(last_success.end_time) if last_success else None,
        "entries": last_success.number_of_entries if last_success else 0,
        # Counted over the last 10 runs at most.
        "consecutiveFailures": consecutive_failures,
        "stale": last_success is None or now - last_success.end_time > STALE_AFTER,
    }
