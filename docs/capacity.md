# Capacity analysis: 20,000 organizations, 10,000 checks per day

Verification record for **REQ-PERF-005** (method A, analysis), with the load figures behind **REQ-PERF-001** and **REQ-PERF-004**. Written 2026-12-04 for the operator story (Priority M). The targets come from the customer's estimate in SRS 3.3.1 and are still to be confirmed (OD-07).

**Result:** the design scales to the target. Instances are stateless, every organization's data is reached through an organization index, and lists are paged. The database grows by about **8 GB a year**, and the queries that users trigger stay fast no matter how big the tables get. The free tiers will not carry that load, though, and four points need work before real customer traffic arrives. They are listed in [What has to change](#what-has-to-change-before-the-target-load) and need team or customer decisions.

## 1. Load model

| Figure | Value | Source or assumption |
|---|---|---|
| Organizations | 20,000 | SRS REQ-PERF-005 |
| Users | 100,000 (5 per organization) | SRS REQ-PERF-005 |
| Checks per day at peak | 10,000 | SRS REQ-PERF-005 |
| Stored requests per year | 3.65 million (SRS: ~3.7 million) | 10,000 × 365 |
| Result rows per request | 7 (one per check: vatValid, nameMatchesVat, listedAsFakeCompany, onHfuList, inCompanyRegister, inBusinessLicenseRegister, hasRequiredLicenses); 6 since SCRUM-100 removed hasRequiredLicenses, so the sizes below are slightly high | `checks/sources/__init__.py` |
| Share of checks in business hours | 90 % within 10 h (07–17 Vienna) | assumption: construction offices, ERP jobs during the day |
| Average rate in business hours | 15 checks/min | 9,000 / 600 min |
| Short peak | 10 × the average = 150 checks/min | assumption: ERP batch imports. **REQ-PERF-004's 200/min covers it.** |
| Average per organization | 0.5 checks per day, ~180 per year | 10,000 / 20,000. Real use is skewed: the analysis below gives the largest organization about 4 % of all checks. |

## 2. Application servers

**Concurrency.** By Little's law, requests in progress = arrival rate × time per request. At 200 checks/min (3.3 per second):

| Situation | Time per check | Checks in progress |
|---|---|---|
| All sources answer normally (VIES, then the Firmenbuch, then BMF and GISA, HFU alongside; SCRUM-96) | about 2–3 s (assumption, to be measured with the latency test) | 7–10 |
| One source times out | its 8 s budget (REQ-INT-013) plus the normal time of the sources after it, about 10 s | **about 33** |
| VIES, Firmenbuch and GISA all time out (synchronous API check) | 24 s, the three budgets one after the other (SRS 2.17, REQ-INT-013) | 80 |
| Web form check of a partner with many licenses | no GISA budget (SRS 2.16): PORR has about 55 licenses, read 5 at a time since SCRUM-100 (up to 0.83 s per call), so about 10 s for GISA | depends on the share of form checks |

A failing source makes every check wait its full 8 seconds, and since SCRUM-96 the sources after it start only then, so the worst case is what sizes the threads. `gunicorn.conf.py` now starts 2 processes with 8 threads each, 16 checks at a time. Before this change gunicorn ran with its defaults: one synchronous process (more only if `WEB_CONCURRENCY` was set), each handling one check at a time. At 200/min the requests would have queued until gunicorn killed the process after 30 s. 16 threads cover normal operation. During a single-source outage at 200/min, the queue would grow by about 1.4 requests a second. **To meet REQ-PERF-004 during an outage, run 40 threads: `WEB_CONCURRENCY=4` and `GUNICORN_THREADS=10` on a 2 GB instance, or 2 instances with 20 threads each.** Three sources down at once (80 checks in progress) is not covered by these sizes; requests then queue and some may reach the timeout. Each check also starts up to 5 short-lived source threads (`checks/runner.py`), about 165 threads at 33 checks in progress, which Linux handles without trouble.

**The gunicorn timeout is 120 s (SCRUM-100).** A synchronous API check takes at most 24 s (SRS 2.17). Checks started in the web form have no GISA budget since the customer decision of 03.12. (SRS 2.16); SCRUM-100 reads a large builder's licenses 5 at a time (about 10 s for 55) and stops a hanging GISA after 100 s (`UNBUDGETED_LIMIT`), so the longest form check stays below 120 s. The figures in this section have to be checked again with times measured by the latency test.

**CPU.** Render's free instance gets 0.1 CPU. A check parses JSON, validates input, writes 8 rows and builds the response. It also loads the whole BMF list (~1,700 rows) as Django objects, because `checks/sources/bmf.py` matches it in Python. Matching alone measured 5.3 ms per check in the worst case (VAT number, FN and name, no hit) on a full CPU core in this analysis. Building 1,700 ORM objects comes on top. At 3.3 checks per second, even 30 ms of CPU per check needs 0.1 CPU, the free instance's whole share. **Expect the free instance to fail the throughput test because of CPU; the Starter instance (0.5 CPU, $7/month) is the smallest realistic size.** The throughput test keeps the BMF source real so that this shows up in the measurement (docs/load-test.md).

**Memory.** Each gunicorn process holds one copy of Django, roughly 60–100 MB. 2 processes fit into 512 MB, and 4 need the 2 GB instance.

**Stateless instances (REQ-PERF-005).** Every piece of state that matters lives in PostgreSQL: sessions, the rate-limit counter on the user row, the cache table, stored checks, sync log and alerts. Static files are built into each deploy (WhiteNoise). Two things are kept in memory per process, and losing them only costs monitoring precision. They are the health endpoint's 30-second cache and the 15-minute window of the 5xx alert, which each process counts for the requests it served (docs/observability.md). More instances therefore need no code change. On Render, a paid instance type is required. Autoscaling needs a Pro workspace ($25/month).

## 3. Database

### Size, measured

Measured on PostgreSQL 16 with tables shaped like `checks_checkrequest` and `checks_checkrequestresult`, all their indexes, and **365,000 synthetic requests with 2,555,000 results**. That is one tenth of a year at the target rate, spread over 20,000 organizations with a skew toward a few large ones. The result details used realistic JSON for each source.

| Table | Rows | Table incl. TOAST | Indexes | Total |
|---|---|---|---|---|
| requests | 365,000 | 54 MB | 42 MB | 95 MB |
| results | 2,555,000 | 444 MB | 221 MB | 665 MB |
| **per stored request** | | | | **≈ 2.2 KB** |
| users (separate measurement) | 100,000 | | | 35 MB |

| | After 1 year | After 3 years |
|---|---|---|
| Stored checks | 3.65 M requests, 25.6 M results | 11 M requests, 77 M results |
| Size, freshly built indexes | ≈ 8 GB | ≈ 24 GB |
| Size with typical index growth (UUID keys insert at random places, about +30 % on indexes) | ≈ 9 GB | ≈ 27 GB |

The results table makes up 87 % of the size. Its unique index on `(request_id, check_name)` alone is 136 MB per tenth of a year. Django also creates a separate index on `request_id` for the foreign key (30 MB per tenth). The unique index already starts with `request_id`, so the separate one adds nothing. Dropping it (`db_index=False` on the foreign key) saves about 0.3 GB a year. This is a small change, and it is left to the team.

Organizations, users, tokens, invitations and the BMF list together stay under 100 MB.

### Query times, measured on the same data

| Query | Time | Grows with the table? |
|---|---|---|
| Checks page: newest 50 requests of the largest organization (index `organization, -received_at`) | 0.2 ms | no |
| Health endpoint: results of the last 24 h per source (new index on `received_at`, `checks/migrations/0006`) | 250 ms with PostgreSQL's default `random_page_cost = 4` (scans the whole results table); **36 ms with `random_page_cost = 1.1`** (index lookups) | yes with the default, no with 1.1 |
| Report: all requests of the largest organization for 30 days (11,028 requests, 77,196 results) | 134–300 ms in the database | with the organization's volume |

`random_page_cost = 1.1` is the usual value for SSD storage. With it, PostgreSQL uses the indexes for the health query, and the time depends only on the last 24 hours, not on the size of the table. **Action: run `SHOW random_page_cost;` on Neon, and if it says 4, run `ALTER DATABASE neondb SET random_page_cost = 1.1;`.** The health endpoint also caches its source counts for 30 seconds per process, so even the slow plan runs at most twice a minute per process.

### Connections

Each thread of an instance keeps a connection for up to 60 s (`CONN_MAX_AGE`). The BMF adapter also opens a new connection in its source thread for every check and closes it afterwards (`checks/sources/bmf.py`), which means 3.3 new TLS connections a second at the peak. Use **Neon's pooled connection string** (`-pooler` in the host), which is meant for many short connections. Reading the BMF list once per process and refreshing it after each sync would remove both the connection and most of the CPU cost per check. That is a candidate for a later ticket if the throughput test shows CPU or connection time as the bottleneck.

## 4. External sources

At 10,000 checks a day there are about 10,000 VIES queries, up to 10,000 each for HFU and Firmenbuch (Austrian partners only), and for GISA one search plus one detail call per license. Since SCRUM-100 every license is read (SRS 2.16), about 55 calls for a large builder, and GISA's quota of 200 detail calls per minute per key is enforced in `checks/sources/gisa.py`, retries included; above it, form checks wait and API checks turn UNKNOWN. The count is kept per process: by default each process gets 200 / `WEB_CONCURRENCY` (50 with `WEB_CONCURRENCY=4`). **With several instances** (recommendation 1 below) the processes of all instances share the key's 200 calls, so set `GISA_DETAILS_PER_MINUTE` to 200 / (instances × `WEB_CONCURRENCY`), e.g. 25 for 2 instances with 4 processes each. None of the sources publishes a quota that covers this, and VIES answers `MS_MAX_CONCURRENT_REQ` when a member state is busy, which we report as UNKNOWN / SOURCE_UNAVAILABLE. **Risk:** at the target load, the sources' terms of use and throttling are the limit (REQ-COMP-004), not our servers. The health endpoint shows success and timeout counts per source, so the operator sees this coming.

## 5. Logs

There is one access line per request (about 350 bytes) plus warnings. At 10,000 checks and about three times as many page and API calls, that is roughly 40,000 lines and 15 MB a day. Render keeps 7 days on the Hobby plan and limits logging to 6,000 lines per minute per instance. 200 checks per minute write about 400 lines.

## 6. Cost at the target load

Prices from the providers' pricing pages, December 2026. Any paid service needs the customer's approval first (REQ-COST-001).

| Item | Free tier | At the target load |
|---|---|---|
| App (Render) | Free: 0.1 CPU, 512 MB, sleeps after 15 min without requests, 750 instance hours per workspace and month | 1 CPU / 2 GB at $25/month with `WEB_CONCURRENCY=4`, or 2 × 0.5 CPU / 512 MB at $7 each |
| Database (Neon) | Free: 1 GB storage per project, 100 CU-hours per month, always scales to zero after 5 min | Launch: compute $0.106 per CU-hour; 0.25 CU around the clock ≈ $19/month, 1 CU ≈ $77/month; storage $0.35 per GB-month, about $3 in year 1 and $10 in year 3 |
| Keycloak (Render) | Free instance is too small (OD-10) | 1 CPU / 2 GB at $25/month |
| Uptime monitor (UptimeRobot) | Free: 50 monitors, 5-minute checks | free |
| **Total** | | **about $70–130/month** |

At the target load, the free database would be full after about 45 days (1 GB at 22 MB per day).

## What has to change before the target load

1. **Instance size, threads and timeout.** Use at least a Starter instance (0.5 CPU). For REQ-PERF-004 during a source outage, run 40 threads (`WEB_CONCURRENCY=4` and `GUNICORN_THREADS=10` on 2 GB, or 2 instances). The gunicorn timeout is 120 s (SCRUM-100, section 2). Confirm with the throughput test (docs/load-test.md). This is a customer decision because of cost (REQ-COST-001).
2. **Paid database plan** when stored data nears 1 GB, and `random_page_cost = 1.1` (section 3).
3. **Cap the report.** `GET /api/v1/checks` returns every matching request without paging (REQ-FUNC-053). The largest organization in this analysis has about 11,000 requests per month. A year's report would be about 130,000 requests, roughly 300 MB of JSON, built in memory on a 512 MB instance. Proposal: refuse reports over 10,000 requests with a 400 that asks for a shorter date range, or stream the answer. This changes REQ-FUNC-053, so it goes through REQ-CM-001 and the customer.
4. **Retention of stored checks.** Nothing deletes stored checks except a user deleting them (REQ-FUNC-060), so the database grows by about 8 GB a year without end. How long evidence must be kept is an open question for the customer, to add to Appendix F. Past roughly 50 million result rows, partition the results table by month.
5. **Source quotas.** Ask the operators of GISA, the Firmenbuch and HFU whether 10,000 queries a day (60,000 for GISA) are within their terms (section 4).

## How the figures were measured

The tables were built in a local PostgreSQL 16.15 with the columns and indexes of the Django models, including the new `received_at` index. They were filled with `generate_series`: 365,000 requests 8.64 s apart, organization IDs drawn as `1 + floor(20000 × random()³)`, and 7 results per request with realistic `details`. Then `VACUUM ANALYZE`. Sizes come from `pg_table_size` and `pg_indexes_size`, and times from `EXPLAIN ANALYZE`. The BMF matching time comes from `find_match` over 1,700 synthetic entries, averaged over 300 runs. Freshly built indexes are tighter than indexes that grow row by row, hence the +30 % row in the size table. These are estimates, to be checked against Neon's own storage figures once real data exists.
