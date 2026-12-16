# Load tests (REQ-PERF-001, REQ-PERF-004)

`loadtest/run.py` sends check requests on a fixed schedule and judges the answers. It needs only `requests`, which the app already uses. Each run prints a summary, ends with `PASSED` or `FAILED: <reason>` (exit code 0 or 1), and with `--report file.json` writes every request's status, duration and `X-Request-Id`. Attach that file to the Jira item as evidence. Tokens are read from a file (one per line) or the `BPC_TOKENS` variable, never from the command line.

| Test | Requirement | Against | Passes when |
|---|---|---|---|
| `latency` | REQ-PERF-001: p95 ≤ 10 s "with 100 requests against real sources" | production, real sources | all 100 checks answer 200 and the 95th percentile of their response times is ≤ 10 s |
| `throughput` | REQ-PERF-004: 200 checks per minute for 5 minutes, no errors other than 429 | a **test service with stub sources** on a copy of the database | every answer is 200 or 429, none fails or times out (30 s, the same as gunicorn's provisional timeout; docs/capacity.md), and ≥ 95 % of the 1,000 checks were sent within 1 s of their planned time |

The times are measured at the client, network included, so they are a little worse than the server's. The server's own time per request is the `durationMs` of its log line (docs/observability.md). The 95th percentile uses the nearest-rank method: with 100 checks, it is the 95th fastest.

## 1. Latency against the real sources (REQ-PERF-001)

1. Create an API token for a Request User of the team's own test organization on `/tokens/` in production. Put it in `tokens.txt`.
2. Put the VAT numbers of 5–10 real Austrian companies in `vats.txt`, one per line, for example the team's own test partners from SRS 4 "Test data". Real partners make every source run its full path: the VIES name, then the Firmenbuch and GISA lookups. An invalid number would stop early and look faster than reality.
3. Open the site once, so the service is awake, then run:
   ```bash
   python -m loadtest.run latency --url https://<your-service>.onrender.com --tokens tokens.txt --vat-file vats.txt --report latency.json
   ```
   This sends 100 checks at 25 per minute, below the limit of 30 per user (REQ-SEC-003), so the run takes about 4 minutes. With tokens of several users you can raise `--rate`.
4. `checksWithUnavailableSources` in the summary counts checks in which a source answered UNKNOWN / SOURCE_UNAVAILABLE. REQ-PERF-001 applies "when all sources respond normally": if a source was down during the run, note it next to the result, or run the test again later. The health endpoint shows the source's state.

The run stores 100 checks in the test organization. Delete them afterwards if the team doesn't want them there.

## 2. Throughput with stub sources (REQ-PERF-004)

Running 200 checks a minute for 5 minutes against the real sources would send VIES, HFU, the Firmenbuch and GISA 1,000 queries each just to test our service, beyond their terms of use (REQ-COMP-004). Production would also store 1,000 test checks. So this test runs against a separate Render service on a copy of the database, started with `loadtest/stub_wsgi.py`. That module replaces the live sources with stubs that wait 0.3–2 s and answer UNKNOWN with `details.stub: true`. Everything else is the real app: tokens, rate limit, validation, the runner's threads, the BMF lookup in the database and storing every request.

1. **Database copy:** Neon → the project → Branches → *Create branch* from `main`. The branch is a separate copy, free on the Free plan. Copy its connection string.
2. **Test users:** with `DATABASE_URL` set to the branch, on your own machine:
   ```bash
   python -m loadtest.seed --users 8 --tokens-file tokens.txt --confirm-not-production
   ```
   200 checks per minute need at least 7 users, because each user may start 30 per minute. With 8 users each starts 25.
3. **Test service:** Render → New → Web Service → this repository, same settings as the app (README "Deployment") with three differences:
   - Start Command `gunicorn loadtest.stub_wsgi:application --bind 0.0.0.0:$PORT`
   - `DATABASE_URL` = the branch's connection string
   - **the same instance type as production**, because the result only says something about that size

   Leave out the source API keys, since the stubs don't use them. Don't trigger the deploy hook from CI for this service.
4. **Run:**
   ```bash
   python -m loadtest.run throughput --url https://<test-service>.onrender.com --tokens tokens.txt --report throughput.json
   ```
5. **Clean up:** suspend or delete the test service and delete the Neon branch.

The capacity analysis expects the free instance (0.1 CPU) to fail this test because of CPU, and the 0.5 CPU instance to pass (docs/capacity.md, section 2). If it fails, the summary shows how: answers that are neither 200 nor 429, or timeouts, mean the server is overloaded, and their request IDs can be looked up in the test service's log. To find the limit, repeat with `--rate 100`, `150`, and so on. To simulate an outage, set `LOADTEST_SOURCE_SECONDS=8,8` on the test service: every stub then waits its full budget, and since the stubs run in the same chain as the real sources (VIES, then the Firmenbuch, then BMF and GISA), every check takes 24 s. That is the case of three sources down at once, which the sizes in docs/capacity.md don't cover, so expect timeouts there. The single-source outage that sizes the threads (about 10 s per check, 40 threads) can't be set with the stubs, which all wait the same time.

**Locally** (no Render needed, but your laptop is not the production instance): run PostgreSQL, `python -m loadtest.seed …` against it, then `DJANGO_DEBUG=true gunicorn loadtest.stub_wsgi:application` and `python -m loadtest.run throughput --url http://127.0.0.1:8000 --tokens tokens.txt`.

## Results

Record each run here, with the date, the instance type and the report file in Jira.

| Date | Test | Target | Instance | Result | p95 | Notes |
|---|---|---|---|---|---|---|
| | latency | production | | | | |
| | throughput | stub service | | | | |
