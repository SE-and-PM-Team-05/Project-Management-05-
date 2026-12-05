# OWASP Top 10:2025 review

Verification record for **REQ-SEC-008**: "The application should be reviewed against the OWASP Top 10 before acceptance. Checklist completed, no open high-severity findings."

- **Reviewed:** 2026-12-05, code on `main` including SCRUM-35 (Super Admin), SCRUM-36 (German/English) and SCRUM-104 (error pages), plus the three SCRUM-38 pull requests (CSP, backups, legal pages). Reviewed by: the author of SCRUM-38; second review in the pull request. SCRUM-37 (logs and alerts) closes findings 8 and 9; repeat A09 and A10 once it is merged.
- **Scope:** the Django app (web pages, REST API, admin site), its configuration (`config/settings.py`, `gunicorn.conf.py`, `build.sh`), the GitHub Actions workflows and the Keycloak realm (`keycloak/`). The hosting providers' own security is out of scope.
- **Method:** each category of the [OWASP Top 10:2025](https://owasp.org/Top10/2025/) checked against the code, with the test or setting that shows it.
- **Severity:** *high* = exploitable over the internet and exposes another organization's data, credentials or the server; *medium* = needs another weakness or an insider, or weakens a defence; *low* = hardening.

**Result: no open high findings.** Three medium findings were fixed in SCRUM-38. Five medium findings remain open: four for team or customer decisions, one being fixed by SCRUM-37 (table at the end). The review is repeated before final acceptance and after any change to login, tokens, tenant isolation or deletion (README, AI agents: security-sensitive code).

## A01:2025 Broken Access Control (includes SSRF)

| Check | Status | Evidence |
|---|---|---|
| Every query is scoped to the user's organization; another organization's data answers 404 | OK | `checks.listing.visible_check_requests`, `accounts.tokens.visible_tokens`, `get_object_or_404(..., organization=...)` in `accounts/views.py`; tests for REQ-FUNC-013 in `test_check_detail.py`, `test_check_list.py`, `test_api_tokens.py`, `test_team_management.py` |
| Roles checked on the server for every action (SRS Appendix A) | OK | role checks in each view; `test_navigation.py`, `test_own_checks.py`, `test_team_management.py`. The Super Admin's sync button posts to an admin view that needs a logged-in superuser and a CSRF token (`checks/admin.py`) |
| The Super Admin never sees check content (REQ-FUNC-063) | OK | no admin page for `CheckRequest`; `check_detail` answers 403 |
| State-changing requests need POST and a CSRF token; Bearer calls are limited to `/api/` | OK | `require_POST`, `CsrfViewMiddleware`, `ApiTokenMiddleware`; `test_api_bearer.py` |
| Deactivated users lose their session and tokens at once | OK | `KeycloakBackend.get_user`, `User.save`; `test_api_bearer.py`, `test_team_management.py` |
| SSRF: no URL comes from user input | OK | each adapter calls fixed endpoints (`checks/sources/*.py`); user input goes only into request bodies |
| Public pages show nothing of any organization | OK | home, terms, privacy notice, Impressum and the error pages render no organization data; every other page needs a login |
| Redirect after switching the language goes only to our own pages | OK | Django's `set_language` checks `next` with `url_has_allowed_host_and_scheme` (SCRUM-36) |

## A02:2025 Security Misconfiguration

| Check | Status | Evidence |
|---|---|---|
| Debug off in production, secret key and Keycloak secret required | OK | `config/settings.py` refuses to start without them; CI runs `check --deploy --fail-level WARNING` |
| HTTPS only, HSTS, secure cookies, `ALLOWED_HOSTS` | OK | `config/settings.py` (REQ-SEC-001, REQ-SEC-006) |
| X-Frame-Options, X-Content-Type-Options, Referrer-Policy, Cross-Origin-Opener-Policy | OK | Django's defaults with `SecurityMiddleware` and `XFrameOptionsMiddleware` |
| **Content-Security-Policy** | **fixed in SCRUM-38** (was medium) | `config/security.py`: scripts only from our own files, no inline scripts, no framing, forms only to us and Keycloak. The four inline `onclick` handlers moved to `static/js/app.js`. `test_security.py` checks the header and that no template has an inline script again. |
| Permissions-Policy | fixed in SCRUM-38 (low) | `config/security.py` |
| Errors show no details | OK | API answers `INTERNAL_ERROR` without details (REQ-INT-012); `templates/500.html` (SCRUM-104) shows a plain message |
| Admin at the default path `/admin/` | low, accepted | password login with lockout (A07); moving the path adds little |

## A03:2025 Software Supply Chain Failures

| Check | Status | Evidence |
|---|---|---|
| Dependencies pinned in lock files; few libraries, each agreed in the team | OK | `requirements.txt`, `requirements-dev.txt` (pip-compile), AGENTS.md |
| **Known vulnerabilities in dependencies are noticed** | **fixed in SCRUM-38** (was medium) | `.github/dependabot.yml`: weekly update pull requests for pip, GitHub Actions and the Keycloak image. Also switch on Dependabot alerts and security updates under Settings → Code security. |
| GitHub Actions referenced by version tag, not commit SHA | **medium, open** | a moved tag could run other code in CI with access to the secrets. Pin each `uses:` to a full commit SHA; Dependabot keeps SHAs current. |
| Lock files without hashes | low, open | `pip-compile --generate-hashes` would let pip refuse changed packages |
| Keycloak image by tag (`26.4`) | low, accepted | official image; Dependabot proposes updates |

## A04:2025 Cryptographic Failures

| Check | Status | Evidence |
|---|---|---|
| TLS for all traffic; HSTS | OK | REQ-SEC-001; Render ends TLS; Neon connection strings use `sslmode=require` |
| Passwords | OK | users: Keycloak (salted hashes); Super Admin: Django's PBKDF2 (REQ-SEC-002) |
| API tokens 320 bits, stored only as SHA-256; invitation tokens 256 bits, hashed | OK | `ApiToken.issue`, `accounts/views.py`; a fast hash is right for long random tokens |
| Secrets only in environment variables, never logged | OK | README, Secrets; the adapters never log their keys (`test_checks_firmenbuch.py` checks the log); SCRUM-37 adds redaction of every log line as a safety net |
| **Backups** | **fixed in SCRUM-38** (backups pull request) | the dump is AES-256 encrypted with a long random passphrase before it leaves the runner (`.github/workflows/backup.yml`); the repository is public, so any logged-in GitHub user can download the artifact |

## A05:2025 Injection

| Check | Status | Evidence |
|---|---|---|
| SQL | OK | ORM only, parameterized; the one raw statement is the health check's constant `SELECT 1` (REQ-SEC-005) |
| Input validated against a schema on the server | OK | `checks/forms.py`, `accounts/validators.py`; `test_checks_api.py` (REQ-FUNC-030, REQ-SEC-005) |
| HTML (XSS) | OK | Django templates escape by default; no `|safe`, `mark_safe` or `autoescape off` in the code; the CSP (A02) stops injected scripts as a second line |
| XML from the sources | OK | `xml.etree.ElementTree` doesn't load external entities, and Python 3.14's expat limits entity expansion |
| Log injection | low, open | log lines are plain text, so a value with a line break could fake a line; SCRUM-37 writes JSON, where it can't |

## A06:2025 Insecure Design

| Check | Status | Evidence |
|---|---|---|
| Rate limit per user across tokens and the web form | OK | REQ-SEC-003, `accounts/rate_limit.py`, `test_api_rate_limit.py` |
| A failing source can't turn into a pass | OK | UNKNOWN is never a pass; `allChecksPassed` is false with any UNKNOWN (REQ-FUNC-047) |
| Evidence can't be changed | OK | `ImmutableModel` (REQ-FUNC-051) |
| `GET /api/v1/checks` returns any number of requests in one answer | **medium, open** | an authenticated user of a large organization can make the app build hundreds of MB in memory (capacity analysis, SCRUM-37). Proposal: cap or stream the report; changes REQ-FUNC-053, so through REQ-CM-001. |

## A07:2025 Authentication Failures

| Check | Status | Evidence |
|---|---|---|
| Lockout after 5 failed logins for 15 minutes | OK | Keycloak brute-force protection; admin login `accounts/lockout.py` (REQ-SEC-004) |
| Only verified email addresses; staff can't log in through Keycloak | OK | `KeycloakBackend.verify_claims`, `filter_users_by_claims`; `test_login.py` |
| Sessions: 8 h without activity, renewed per request, ended in Keycloak too on logout | OK | REQ-SEC-006; `keycloak_logout_url` |
| Tokens revocable, checked on every call | OK | REQ-FUNC-023; `test_api_bearer.py` |
| **No second factor for the Super Admin** | **medium, open** | the most powerful account has only a password with lockout. Options: a TOTP library such as `django-otp` (needs a team decision on a new library) or restricting `/admin/` by IP. |
| No second factor offered to users | **medium, open** | Keycloak supports one-time passwords (OTP) as a required action; switching it on is configuration in the realm, but changes the users' login and should be agreed with the customer. |
| Minimum password length 8 | low, accepted | Keycloak policy; 8 is the minimum NIST accepts, 12 would be stronger |

## A08:2025 Software or Data Integrity Failures

| Check | Status | Evidence |
|---|---|---|
| Only green builds on `main` deploy; reviews required | OK | REQ-BUILD-001, branch protection, `ci.yml` |
| No unsafe deserialization | OK | sessions use Django's JSON serializer; no `pickle` or `yaml.load` on input |
| Sync data checked before it replaces the list | OK | a shorter list is refused, one transaction (REQ-REL-002) |
| Backups verified by restoring them | OK | restore job in `backup.yml`, `verify_restore` (REQ-AVAIL-003; SCRUM-38 backups pull request) |

## A09:2025 Security Logging & Alerting Failures

| Check | Status | Evidence |
|---|---|---|
| Structured logs with request and organization ID, without secrets | **medium, open** | logs are plain text without request or organization ID (REQ-OBS-001); being fixed by SCRUM-37 |
| Alerts on failures | **medium, open** | only GitHub's email for a failed scheduled sync; no alert for server errors (REQ-OBS-003); being fixed by SCRUM-37 |
| Failed logins recorded | OK | Keycloak login events; admin: `LoginFailure` |
| Audit log of user actions (role changes, deletions) | low, open | SRS Appendix A lists an audit log for Org Admins; it isn't built yet and is tracked in the backlog |

## A10:2025 Mishandling of Exceptional Conditions

| Check | Status | Evidence |
|---|---|---|
| Errors fail closed | OK | a failed source is UNKNOWN, never TRUE (REQ-REL-001); a token check that raises answers 500, never lets the call through (`ApiTokenMiddleware`); a failed rate-limit update answers 500 |
| No partial records | OK | atomic storage (REQ-REL-004); failed sync keeps the last copy (REQ-REL-002) |
| Unexpected errors logged without leaking | OK | JSON 500 without details; traceback only in the log, redacted |
| Timeouts on every outbound call | low, open | 8 s per source (REQ-INT-013) and gunicorn's default 30 s per request; SMTP has no timeout, so a blocked mail port makes an invitation hang until gunicorn ends the request. SCRUM-37 sets `EMAIL_TIMEOUT = 10`. |

## Findings

| # | Category | Finding | Severity | Status |
|---|---|---|---|---|
| 1 | A02 | No Content-Security-Policy; inline event handlers | medium | **fixed** (SCRUM-38) |
| 2 | A03 | No automatic notice of vulnerable dependencies | medium | **fixed** (SCRUM-38, Dependabot) |
| 3 | A04 | Backups would hold customer data in a public repository's artifacts | medium | **fixed** (SCRUM-38 backups pull request, encrypted) |
| 4 | A03 | GitHub Actions pinned by tag, not SHA | medium | open, team |
| 5 | A06 | Report endpoint has no size limit | medium | open, customer (REQ-CM-001) |
| 6 | A07 | No second factor for the Super Admin | medium | open, team |
| 7 | A07 | No second factor offered to users | medium | open, customer |
| 8 | A09 | Logs not structured; no alert on server errors | medium | open, fixed by SCRUM-37 |
| 9 | A05, A10 | Plain-text log lines; no SMTP timeout | low | open, fixed by SCRUM-37 |
| 10 | A02, A03, A07, A09 | Admin path, lock-file hashes, image digest, password length 8, audit log | low | accepted or in the backlog |
