# Observability: logs, health, alerts, uptime

Operator documentation for **REQ-OBS-001**, **REQ-OBS-002**, **REQ-OBS-003** and **REQ-AVAIL-001**. Load tests: [load-test.md](load-test.md). Capacity: [capacity.md](capacity.md).

## Logs (REQ-OBS-001, REQ-SEC-007)

Every log line the app writes is one JSON object on stdout (`monitoring/logs.py`):

```json
{"timestamp": "2026-12-04T09:42:10.123Z", "level": "INFO", "logger": "monitoring.requests",
 "message": "POST api/v1/checks 200 1834 ms", "requestId": "3f2a9c0e8b7d4e51a6c2f0e9d8b7a6c5",
 "organizationId": 17, "method": "POST", "route": "api/v1/checks", "status": 200, "durationMs": 1834}
```

- **Request ID.** Every request gets one, returned in the `X-Request-Id` response header. If the caller sends its own `X-Request-Id` (8–64 letters, digits, `.`, `_` or `-`), that one is used, so a customer's ERP can match its log to ours. Anything else is replaced. Lines that the sources write from their own threads carry the same ID (`checks/runner.py` copies the context into each thread). A run of the daily sync gets one ID for all its lines (`sync-…`).
- **Organization ID.** This is the organization of the logged-in user or the token's owner. It is `null` before login, for the Super Admin and in the sync job. No user ID, email address or IP address is logged.
- **One line per request.** It holds the method, the URL pattern (`api/v1/checks/<uuid:request_id>`, not the path itself), status and duration. The path and query string are left out because an invitation link carries its token in the path and the report's filters carry search terms. `/healthz` and static files are not logged.
- **No secrets.** Before a line is written, these are removed from the message, the exception text and every extra field: API tokens (`bpc_…`), `Bearer …` values, `password=` / `apikey=` / `token=` / `secret=` pairs, GISA's `<Apikey>` element, passwords in URLs, invitation tokens, and the values of `DJANGO_SECRET_KEY`, `KEYCLOAK_CLIENT_SECRET`, `EMAIL_HOST_PASSWORD`, `FIRMENBUCH_API_KEY` and `GISA_API_KEY`. Each is replaced with `[REDACTED]`. This is a safety net: code should still never log a secret.
- **gunicorn** writes its own lines (start, stop, worker restarts) in the same format (`gunicorn.conf.py`). **Keycloak** writes JSON as well (`KC_LOG_CONSOLE_OUTPUT=json` in `keycloak/Dockerfile`); its lines have no request or organization ID.

**Finding a request:** Render → the service → Logs, search for the request ID from the `X-Request-Id` header or from an alert email.

### Retention: at most 30 days

| Where | What | Retention | Setting |
|---|---|---|---|
| Render (app and Keycloak) | everything the services write | 7 days on the Hobby plan (Pro 14, Scale 30) | fixed by the plan; nothing to set |
| GitHub Actions | logs of the daily sync and CI runs | **90 days by default; must be set to 30** | organization `SE-and-PM-Team-05` → Settings → Actions → General → *Artifact and log retention* → `30` → Save |
| Neon | the database's own logs | not used by us | – |

The GitHub setting only applies to runs that start after the change; older logs keep their 90 days. Since 1 October 2026 the setting also covers workflow runs, check runs and commit statuses. If the team adds a log service later (a Render log stream), set its retention to 30 days or less as well.

## Health endpoint (REQ-OBS-002)

`GET /api/v1/health` is public: no token and no login. It shows only statuses and counts, nothing of any organization.

```json
{
  "status": "degraded",
  "checkedAt": "2026-12-04T09:42:10Z",
  "database": {"status": "ok", "responseTimeMs": 3},
  "sources": [
    {"source": "VIES", "status": "ok", "lastCallAt": "2026-12-04T09:41:55Z",
     "last24h": {"calls": 412, "successes": 405, "timeouts": 4, "errors": 3, "notConfigured": 0}},
    {"source": "BMF", "status": "ok", "lastCallAt": "2026-12-04T09:41:55Z",
     "last24h": {"calls": 398, "successes": 398, "timeouts": 0, "errors": 0, "notConfigured": 0},
     "sync": {"lastRunAt": "2026-12-04T03:18:02Z", "lastOutcome": "success", "lastSuccessAt": "2026-12-04T03:18:02Z",
              "entries": 1712, "consecutiveFailures": 0, "stale": false}},
    {"source": "GISA", "status": "not_configured", "lastCallAt": "2026-12-04T09:41:55Z",
     "last24h": {"calls": 398, "successes": 0, "timeouts": 0, "errors": 0, "notConfigured": 398}}
  ]
}
```

| Field | Meaning |
|---|---|
| `status` | `ok`; `degraded` if any source is `failing`, `not_configured` or `stale`; `down` if the database can't be reached (HTTP **503**, no sources). A failing source never makes the service `down`: checks still answer, with that source's checks UNKNOWN (REQ-REL-001). |
| `database.status` | `ok` with the time of a `SELECT 1`, or `down` with the error type |
| source `status` | from its latest call in the last 24 h: `ok` (answered), `failing` (timeout or error), `not_configured` (API key missing), `no_data` (not asked in 24 h); a list source whose last good sync is over 48 h old is `stale` (REQ-FUNC-073) |
| `last24h` | calls in the last 24 h. *successes*: the source answered; *timeouts*: the source or the runner gave up for time; *errors*: any other failure (network, HTTP 5xx, invalid answer, adapter bug); *notConfigured*: no API key |
| `sync` | list sources only: the sync log (REQ-FUNC-072) |

The sources are **not called** by the endpoint. A public URL that queried VIES or GISA on every call would spend our quota and could be used to flood them. The counts come from the results stored with every check, so they are the same on every app instance. One call costs fewer than ten small queries. Each process reuses the source part for 30 s, while the database ping is always fresh.

## Alerts (REQ-OBS-003)

| Alert | When | Sent by | At most |
|---|---|---|---|
| `BMF sync failed twice in a row` | the second failed run in a row, and every further failed run until one succeeds | the sync job (`checks/sync.py`), in GitHub Actions | once a day |
| `N of M requests ended with 5xx in the last 15 minutes` | a 5xx answer brings the share of 5xx in the last 15 minutes above 5 %, with at least 20 requests in that window | the app (`monitoring/alerts.py`) | once an hour |

Every alert is sent by email to `ALERT_EMAILS`, written to the log at level ERROR (`"message": "Alert: …"`, field `alert`) and stored under `/admin/` → **Alerts**. The stored row is what keeps the same alert from going out twice, also when several processes notice it together.

How the 5xx share is counted: each app process counts its own answers per minute in memory (not `/healthz` or static files). That costs no database write per request, and it still works when the database is down, which is when 5xx answers are most likely. If the database is down, the alert can't be stored, so each process remembers what it has sent. The share is only judged once the window holds at least 20 requests (`ERROR_RATE_MIN_REQUESTS`). Without that minimum, a single 500 at night would be "1 of 1, 100 %" and send an email. The price: with fewer than 20 requests in 15 minutes, even a database outage raises no 5xx alert. At that traffic few users are affected, and the next busy quarter-hour raises it.

### Setup

1. **App (Render → Environment):** `ALERT_EMAILS` = the team's addresses, comma-separated. Email goes through the Brevo settings that already exist (`EMAIL_HOST` …).
2. **Sync job (GitHub → Settings → Secrets and variables → Actions):** add the repository secrets `ALERT_EMAILS`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD` and `DEFAULT_FROM_EMAIL`, with the same values as on Render. `.github/workflows/sync-bmf.yml` passes them on. Without them the alert is only logged and stored. GitHub still emails a failed scheduled run to whoever last changed its `cron` line.
3. **Try it:** see the demo below.

### Demo for the sprint review (REQ-OBS-003 is verified by demonstration)

- **Sync:** on your own machine, against a test database and with `EMAIL_HOST` and `ALERT_EMAILS` set, run two syncs that get a broken feed:
  ```bash
  python manage.py shell -c "from checks.sync import sync_bmf; [sync_bmf(download=lambda: b'not a feed') for _ in range(2)]"
  ```
  Both runs log `INVALID_XML` and keep the stored list. The second run sends the email and adds a row under `/admin/` → Alerts. The automated version is in `tests/test_alerts.py`.
- **5xx:** the automated tests raise 6 server errors among 100 requests and check that exactly one email goes out (`tests/test_alerts.py`). Doing this live would need a broken deploy, so show the test and an Alerts row instead.

## Uptime monitor (REQ-AVAIL-001: 99 % per month)

An external monitor on **UptimeRobot's free plan** (50 monitors, checks every 5 minutes, email alerts, a public status page):

| Setting | Value |
|---|---|
| Monitor type | HTTP(s) |
| URL | `https://<your-service>.onrender.com/healthz` |
| Interval | 5 minutes |
| Timeout | 30 s |
| Alert contacts | the team's addresses (as in `ALERT_EMAILS`) |
| Status page | one public page with this monitor; its 30-day uptime is the evidence for REQ-AVAIL-001 |

**Why `/healthz` and not `/api/v1/health`:** `/healthz` answers without touching the database. A monitor that hit the database every 5 minutes would keep Neon's free compute from ever scaling to zero. That is 0.25 CU × 730 h ≈ 182 CU-hours a month, against a free allowance of 100. Neon would then suspend the database for the rest of the month, and the monitor would cause the outage it is meant to report. With a paid Neon plan, point the monitor at `/api/v1/health` instead (about $19 a month of compute), so database outages are caught too. Until then, a database outage shows up as 5xx answers and their alert.

**The monitor also keeps the free Render service awake.** Render stops a free service after 15 minutes without requests and needs about a minute to start it again, which a monitor would count as downtime. A request every 5 minutes prevents that, but the service then runs around the clock: about 730 of the 750 free instance hours per workspace and month. **A second free service in the same workspace (Keycloak) would use up the hours and stop both until the month ends.** So Keycloak needs a paid instance or another workspace (OD-10).

**Monthly report (verification, method A):** on the first working day of each month, export the previous month's uptime from the status page. The 99 % target excludes outages listed on Render's or Neon's status pages (REQ-AVAIL-001), so note those next to the figure. 99 % allows about 7.2 hours of downtime a month.
