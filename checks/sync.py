"""Daily import of the BMF list of sham companies (REQ-FUNC-070, REQ-FUNC-072, REQ-FUNC-073, REQ-REL-002), and of
the people behind the listed companies for the person-based risk findings (REQ-FUNC-080, SCRUM-39).

`python manage.py sync_bmf` and `python manage.py sync_listed_people` run them; GitHub Actions starts both once a
day, one after the other (.github/workflows/sync-bmf.yml). Every run writes one SyncLog row, successful or not.
Each list is replaced as a whole in one transaction, together with the success row, so a check sees either the
old list with its old sync time or the new list with the new one. A failed run changes nothing but adds its failed
row: the last good copy stays.
"""

import logging
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

from django.db import transaction

from monitoring.alerts import notify

from .models import FakeCompany, ListedCompanyPerson, SyncLog
from .people import normalize_person_name
from .results import utc_now
from .sources import bmf_feed, firmenbuch
from .sources.bmf import normalize_fn

logger = logging.getLogger(__name__)

# A new list with fewer than half the entries of the last good copy is treated as a broken download, not
# as BMF removing half the list; `allow_shrink` overrides this once a person has checked the feed.
MIN_SHARE_OF_LAST_COPY = 0.5

# The people sync reads this many Firmenbuch extracts at the same time; each may take this long with its retry.
# About 1,100 listed companies have an FN (docs/sources/bmf.md), so a run takes a few minutes.
PEOPLE_PARALLEL = 5
PEOPLE_CALL_BUDGET = 15.0
# A run that can't read more than this share of the extracts is treated as a Firmenbuch outage: it fails and keeps
# the last good copy. Fewer unread extracts keep their own last good copy, and the run succeeds.
MAX_UNREAD_SHARE = 0.5


class SyncError(Exception):
    """A sync can't run or its result can't be trusted; `code` is short and language-neutral."""

    def __init__(self, code, detail=""):
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code


def sync_bmf(download=bmf_feed.download, allow_shrink=False):
    """Run one sync and return its SyncLog row; never raises for a feed problem, it logs it instead."""
    start_time = utc_now()
    feed = None
    try:
        feed = bmf_feed.parse(download())
        if not allow_shrink:
            _check_not_shrunk(len(feed.entries))
        with transaction.atomic():
            FakeCompany.objects.all().delete()
            FakeCompany.objects.bulk_create(
                FakeCompany(
                    name=entry.name,
                    vat_number=entry.vat_number,
                    company_register_number=entry.company_register_number,
                    address=entry.address,
                    date_listed=entry.date_listed,
                    is_person=entry.is_person,
                )
                for entry in feed.entries
            )
            # Inside the transaction, so the success row and the new list become visible together and
            # end_time is only written once the list is fully stored (REQ-FUNC-073 stale flag).
            return SyncLog.objects.create(
                source=SyncLog.SOURCE_BMF,
                start_time=start_time,
                end_time=utc_now(),
                outcome=SyncLog.OUTCOME_SUCCESS,
                number_of_entries=len(feed.entries),
                feed_timestamp=feed.build_date,
            )
    except Exception as error:  # Every failure must end in a log row, whatever its cause (REQ-FUNC-072).
        logger.exception("BMF sync failed")
        failed = SyncLog.objects.create(
            source=SyncLog.SOURCE_BMF,
            start_time=start_time,
            end_time=utc_now(),
            outcome=SyncLog.OUTCOME_FAILED,
            feed_timestamp=feed.build_date if feed else None,
            error_message=_describe(error),
        )
        alert_if_failed_twice(SyncLog.SOURCE_BMF)
        return failed


def sync_listed_people(read_people=firmenbuch.read_people, key=None):
    """Read the people of every listed company with an FN from the Firmenbuch; return the run's SyncLog row.

    Never raises for a source problem, it logs it instead, like sync_bmf. The listed companies are the ones the
    last good BMF copy holds; companies without an FN can't be looked up (the Firmenbuch has no VAT search), and
    listed persons need no lookup, because the BMF list names them itself (FakeCompany.is_person).
    """
    start_time = utc_now()
    try:
        key = firmenbuch.api_key() if key is None else key
        if not key:
            raise SyncError("NOT_CONFIGURED", "FIRMENBUCH_API_KEY is not set")
        fns = sorted(
            {normalize_fn(fn) for fn in FakeCompany.objects.values_list("company_register_number", flat=True)} - {""}
        )
        found, unread = _read_people(fns, read_people, key)
        if unread and len(unread) > len(fns) * MAX_UNREAD_SHARE:
            raise SyncError("TOO_MANY_UNREAD", f"{len(unread)} of {len(fns)} extracts could not be read")
        with transaction.atomic():
            # An extract that couldn't be read this time keeps the people of the last good copy.
            kept = list(ListedCompanyPerson.objects.filter(company_register_number__in=unread))
            ListedCompanyPerson.objects.all().delete()
            rows = [
                ListedCompanyPerson(
                    company_register_number=fn,
                    name=person.name[:300],
                    normalized_name=normalize_person_name(person.name)[:300],
                    role=person.role[:200],
                )
                for fn, people in found.items()
                for person in people
                if normalize_person_name(person.name)
            ]
            rows += [
                ListedCompanyPerson(
                    company_register_number=row.company_register_number,
                    name=row.name,
                    normalized_name=row.normalized_name,
                    role=row.role,
                )
                for row in kept
            ]
            ListedCompanyPerson.objects.bulk_create(rows)
            note = f"{len(unread)} of {len(fns)} extracts not read; their last good copy was kept" if unread else ""
            return SyncLog.objects.create(
                source=SyncLog.SOURCE_LISTED_PEOPLE,
                start_time=start_time,
                end_time=utc_now(),
                outcome=SyncLog.OUTCOME_SUCCESS,
                number_of_entries=len(rows),
                error_message=note,
            )
    except Exception as error:  # Every failure must end in a log row, whatever its cause (REQ-FUNC-072).
        logger.exception("Sync of the listed companies' people failed")
        failed = SyncLog.objects.create(
            source=SyncLog.SOURCE_LISTED_PEOPLE,
            start_time=start_time,
            end_time=utc_now(),
            outcome=SyncLog.OUTCOME_FAILED,
            error_message=_describe(error),
        )
        alert_if_failed_twice(SyncLog.SOURCE_LISTED_PEOPLE)
        return failed


def _read_people(fns, read_people, key):
    """({FN: its people}, [FNs whose extract couldn't be read]); an FN the register doesn't know has no people."""

    def read(fn):
        try:
            return read_people(fn, key, time.monotonic() + PEOPLE_CALL_BUDGET) or []
        except Exception as error:
            logger.warning("Firmenbuch extract of FN %s not read: %s", fn, getattr(error, "code", type(error).__name__))
            return None

    with ThreadPoolExecutor(max_workers=PEOPLE_PARALLEL, thread_name_prefix="listed-people") as pool:
        answers = list(pool.map(read, fns))
    found = {fn: people for fn, people in zip(fns, answers, strict=True) if people is not None}
    return found, [fn for fn, people in zip(fns, answers, strict=True) if people is None]


def alert_if_failed_twice(source):
    """Notify the team when the last two runs of a sync both failed (REQ-OBS-003).

    Raised again on every further failed run, at most once a day, until a run succeeds. Never raises: the failed
    run is already logged, and an alert problem must not hide that.
    """
    try:
        last_two = list(SyncLog.objects.filter(source=source).order_by("-start_time", "-id")[:2])
        if len(last_two) < 2 or any(run.outcome != SyncLog.OUTCOME_FAILED for run in last_two):
            return
        last_success = SyncLog.last_success(source)
        since = f"{last_success.end_time:%Y-%m-%d %H:%M} UTC" if last_success else "never"
        runs = "\n".join(f"- {run.start_time:%Y-%m-%d %H:%M} UTC: {run.error_message}" for run in last_two)
        notify(
            f"sync_failed:{source}",
            f"{source} sync failed twice in a row",
            (
                f"The last two {source} syncs failed:\n{runs}\n\n"
                f"Last successful sync: {since}. Checks keep using that copy; "
                + (
                    "after 48 h their results carry stale: true (REQ-FUNC-073).\n"
                    if source == SyncLog.SOURCE_BMF
                    else "the risk findings name the time of that copy (REQ-FUNC-080).\n"
                )
                + "Details: /admin/ → Sync logs and the run in GitHub Actions (Daily BMF sync). "
                'See "Daily BMF sync" in README.md.'
            ),
            period=timedelta(days=1),
        )
    except Exception:
        logger.exception("Checking for repeated sync failures failed")


def _check_not_shrunk(number_of_entries):
    last = SyncLog.last_success(SyncLog.SOURCE_BMF)
    if last and number_of_entries < last.number_of_entries * MIN_SHARE_OF_LAST_COPY:
        raise bmf_feed.FeedError(
            "TOO_FEW_ENTRIES", f"{number_of_entries} entries, the last good copy has {last.number_of_entries}"
        )


def _describe(error):
    """The error for the sync log: the feed's own code first, e.g. "HTTP_503", else the exception's type."""
    if isinstance(error, (bmf_feed.FeedError, SyncError)):
        return str(error)
    return f"{type(error).__name__}: {error}"[:2000]
