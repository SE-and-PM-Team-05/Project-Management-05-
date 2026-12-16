"""The app with the live sources replaced by stubs, for the throughput test (REQ-PERF-004, docs/load-test.md).

NEVER for production: stored checks get stub results. Start it on a test copy of the database only, e.g.

    gunicorn loadtest.stub_wsgi:application --bind 0.0.0.0:$PORT

200 checks per minute for 5 minutes against the real VIES, HFU, Firmenbuch and GISA would send them 1,000 queries,
beyond what their terms of use allow for testing (REQ-COMP-004). The stubs wait like a source does and answer
UNKNOWN / NO_DETAILS_FOUND with `details.stub: true`, so a stored stub result can never pass for a real one.
Everything else is the real app: authentication, rate limit, validation, the runner's threads, the BMF lookup in the
database and storing the request. Settings:

    LOADTEST_SOURCE_SECONDS   how long a stub waits, "min,max" in seconds (default "0.3,2.0")
    LOADTEST_REAL_SOURCES     sources that stay real, comma-separated (default "BMF", which only reads the database)
"""

import logging
import os
import random
import time

from django.core.wsgi import get_wsgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
application = get_wsgi_application()

from checks import runner  # noqa: E402  (needs the app loaded above)
from checks.results import NO_DETAILS_FOUND  # noqa: E402
from checks.sources.base import SourceAdapter  # noqa: E402

logger = logging.getLogger(__name__)


class StubAdapter(SourceAdapter):
    """Answers for a real adapter after a random wait, without calling the source."""

    def __init__(self, real, seconds):
        self.real = real
        self.source = real.source
        self.checks = real.checks
        # The same order as the real sources (VIES, then the Firmenbuch, then BMF and GISA; SCRUM-96), so a check
        # waits as long as it would in production. The stubs pass nothing on: their results are UNKNOWN.
        self.depends_on = real.depends_on
        self.seconds = seconds

    def applies_to(self, partner):
        return self.real.applies_to(partner)

    def run(self, partner, deadline):
        time.sleep(min(random.uniform(*self.seconds), max(deadline - time.monotonic(), 0)))
        return [self.unknown(check, NO_DETAILS_FOUND, details={"stub": True}) for check in self.checks]


def stub_sources():
    low, high = (float(v) for v in os.environ.get("LOADTEST_SOURCE_SECONDS", "0.3,2.0").split(","))
    real = {s.strip() for s in os.environ.get("LOADTEST_REAL_SOURCES", "BMF").split(",") if s.strip()}
    runner.ADAPTERS = [a if a.source in real else StubAdapter(a, (low, high)) for a in runner.ADAPTERS]
    stubbed = [a.source for a in runner.ADAPTERS if isinstance(a, StubAdapter)]
    logger.warning("LOAD TEST: sources %s are stubs (%.1f-%.1f s); results are not real", stubbed, low, high)


stub_sources()
