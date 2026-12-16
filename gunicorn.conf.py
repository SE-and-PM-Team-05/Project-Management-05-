"""gunicorn settings; gunicorn reads this file from the folder it starts in (Render's Start Command, README).

Sized for the load targets (REQ-PERF-001, REQ-PERF-004, docs/capacity.md): a synchronous API check waits up to 24 s
for the sources (VIES, Firmenbuch and GISA 8 s each, one after the other), so one request per process would queue
requests at 200 checks per minute. Threads wait for the sources in parallel while a process holds one copy of Django
in memory. Both numbers can be changed per environment without a deploy of new code: WEB_CONCURRENCY (processes) and
GUNICORN_THREADS (threads per process).
"""

import os
import sys
from pathlib import Path

# The formatter lives in the app; make it importable before gunicorn has loaded the app.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from monitoring.logs import JsonFormatter  # noqa: E402

# 2 processes x 8 threads = 16 checks at the same time. 200 checks per minute at 2-3 s each need about 10; when one
# source times out every check takes about 10 s and needs about 33, which is what WEB_CONCURRENCY=4 with
# GUNICORN_THREADS=10 on a bigger instance is for (docs/capacity.md). Each process needs about 100 MB, so 2 fit into
# Render's 512 MB instances.
workers = int(os.environ.get("WEB_CONCURRENCY", "2"))
threads = int(os.environ.get("GUNICORN_THREADS", "8"))
# A synchronous API check ends after at most 24 s of source time plus storing it. Web form checks have no GISA budget
# (SRS 2.16): a large builder's 55 licenses take about 10 s read 5 at a time, and checks.runner.UNBUDGETED_LIMIT stops
# a hanging GISA after 100 s, so the longest form check (VIES 8 s + Firmenbuch 8 s + 100 s) stays below it (SCRUM-100).
# Render lets a response take up to 100 minutes, so it doesn't cut these requests short.
timeout = 120
graceful_timeout = 30

# gunicorn's own lines (start, stop, worker restarts) in the same JSON format as the app's (REQ-OBS-001). No access
# log: the app writes one line per request with its request ID (monitoring.middleware).
accesslog = None
logconfig_dict = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"json": {"()": JsonFormatter}},
    "handlers": {"console": {"class": "logging.StreamHandler", "formatter": "json", "stream": "ext://sys.stdout"}},
    "root": {"level": "INFO", "handlers": ["console"]},
    "loggers": {
        "gunicorn.error": {"level": "INFO", "handlers": ["console"], "propagate": False},
        "gunicorn.access": {"level": "INFO", "handlers": ["console"], "propagate": False},
    },
}
