# OWASP Top 10 review

Review of BizPartnerCheck against the [OWASP Top 10:2025](https://owasp.org/Top10/2025/) (SRS R11) for REQ-SEC-008: "Checklist completed, no open high-severity findings."

- **Reviewed:** 2026-12-15, code on `main` plus this pull request; production setup as described in the README and [operations.md](operations.md).
- **Severity:** *High* = exploitable from the internet or by a normal user with real impact, fix before acceptance. *Medium* = needs a precondition or only weakens a defence; planned as a ticket. *Low* = hardening.
- **Repeat** before the final acceptance and whenever login, tokens, tenant isolation, dependencies or hosting change. Run `pip-audit -r requirements.txt` (in a separate virtual environment, it is not a project dependency) as part of it.

## Result

| Severity | Open | Fixed in this pull request |
|---|---|---|
| High | **0** | 2 (H1, H2) |
| Medium | 4 (M1–M4) | – |
| Low | 5 (L1–L5) | – |

## Checklist

| Category | What protects us (evidence) | Findings |
|---|---|---|
| **A01 Broken Access Control** (incl. SSRF) | Every query is scoped to the user's organization; another organization's data answers 404 (REQ-FUNC-013, 9 test files). Role checks in views and API (REQ-FUNC-012, REQ-INT-006). Request Users see only their own checks (REQ-FUNC-055). The Super Admin cannot read check contents (REQ-FUNC-063). Source URLs are constants in `checks/sources/*.py`; user input only goes into query parameters or request bodies, never into a host name (no SSRF). | – |
| **A02 Security Misconfiguration** | `DEBUG` off by default; the app refuses to start without `DJANGO_SECRET_KEY` and `KEYCLOAK_CLIENT_SECRET`. HTTPS redirect, HSTS 1 year, Secure/HttpOnly/SameSite cookies, `X-Frame-Options: DENY`, `nosniff`, `Referrer-Policy: same-origin`, `Cross-Origin-Opener-Policy: same-origin` (checked on a response). `ALLOWED_HOSTS` is an explicit list. CI runs `manage.py check --deploy --fail-level WARNING`. No stack traces to users (REQ-INT-005). | M1, L1, L3 |
| **A03 Software Supply Chain Failures** | Dependencies pinned in lock files (`pip-compile`); few libraries (AGENTS.md). | **H1, H2 fixed**; M4, L5 |
| **A04 Cryptographic Failures** | TLS everywhere (Render, Neon `sslmode=require`, SMTP STARTTLS). API tokens: 320 random bits, stored only as SHA-256 (REQ-SEC-002); invitation tokens stored as SHA-256. Passwords only in Keycloak (and Django's PBKDF2 for the Super Admin). Secrets only in environment variables. | – |
| **A05 Injection** | Django ORM only: no `raw()`, `extra()` or cursors in the app. Templates autoescape; no `mark_safe`/`|safe`. Input validated per field (`accounts/validators.py`, REQ-INT-012). XML from sources is parsed with `xml.etree`, which does not resolve external entities. | – |
| **A06 Insecure Design** | 30 checks per minute per user (REQ-SEC-003). Stored checks can't be changed (REQ-FUNC-051). `UNKNOWN` is never a pass (REQ-FUNC-047). Deletion is complete (REQ-COMP-002). | L4 |
| **A07 Authentication Failures** | Keycloak: email verification, minimum length 8, not username/email, lockout 15 min after 5 failures (REQ-SEC-004). Admin login: same lockout in the database. Sessions end after 8 h idle (REQ-SEC-006); logout also ends the Keycloak session. Revoked or expired tokens fail on the next call. | M2 |
| **A08 Software or Data Integrity Failures** | Only green CI on `main` deploys; branch protection with one approval. Sessions and API use JSON, no pickle. Evidence records are immutable. | L2 |
| **A09 Security Logging and Alerting Failures** | Audit log of logins, member and token changes, every API call and deletions, without passwords, tokens or check contents (REQ-FUNC-061, REQ-SEC-007). Alert emails to `ALERT_EMAILS` when a list sync fails twice or more than 5 % of requests in 15 minutes end in 5xx (REQ-OBS-003, SCRUM-37). GitHub emails failed scheduled jobs (sync, backup). | M3 |
| **A10 Mishandling of Exceptional Conditions** | Unexpected errors give a JSON 500 without details (REQ-INT-012). A failing source gives `UNKNOWN / SOURCE_UNAVAILABLE` (fail closed, REQ-FUNC-039). A check is stored atomically or not at all (REQ-REL-004). A failed BMF sync keeps the last good list (REQ-FUNC-073). | – |

## Findings

| ID | Sev. | Category | Finding | Status |
|---|---|---|---|---|
| H1 | High | A03 | Django 5.2.18 had 9 published vulnerabilities, among them SQL injection in `range`/`in` lookups (CVE-2026-132092) and two admin changelist enumerations; the rest concern GIS or features we don't use. | **Fixed:** `requirements.txt` pins Django 5.2.20; `pip-audit` reports no known vulnerabilities. |
| H2 | High | A03, A07 | Keycloak ran the 26.4 image, which no longer gets fixes. Keycloak 26.8.2 fixes, among others, account takeovers, a stored XSS on the login page and session takeover via logout. | **Fixed:** `keycloak/Dockerfile` uses `26.8` (the newest 26.8.x on each build). Deploy the Keycloak service by hand after a manual backup (operations.md). |
| M1 | Medium | A02 | No Content-Security-Policy. Inline `onclick` handlers (team page, API tokens page, report print link) must move into a static script first, or a CSP would break the confirmation dialogs. Autoescaping limits the risk. | Open – follow-up ticket. |
| M2 | Medium | A07 | The Super Admin logs in at `/admin/` with a password only, no second factor. | Open – follow-up ticket (e.g. an OTP for the admin login). |
| M3 | Medium | A09 | No alert when the service is down or a deploy fails. Error rates and failed syncs alert by email since SCRUM-37, but an app that doesn't run can't send its own alert. | Partly fixed by SCRUM-37. Open: Render's deploy-failure notifications and an external uptime monitor (REQ-AVAIL-001). |
| M4 | Medium | A03 | New vulnerabilities in dependencies are noticed only when someone checks. | Open – turn on Dependabot *alerts* (Settings → Code security; alerts only, no automatic PRs, as PRs need a Jira key) and run `pip-audit` at each review. |
| L1 | Low | A02 | HSTS preload is off (`security.W021` silenced) until the team has its own domain. | Accepted. |
| L2 | Low | A08 | GitHub Actions are pinned by version tag, not by commit SHA. | Accepted for the course. |
| L3 | Low | A02 | Keycloak's bootstrap admin variables must be removed on Render after the first start (README step 7). | Check on Render. |
| L4 | Low | A06 | An Org Admin can send any number of invitation emails. | Accepted; audit log records each one. |
| L5 | Low | A03 | Lock files have no hashes (`pip-compile --generate-hashes`). | Accepted. |
