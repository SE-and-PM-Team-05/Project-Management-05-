# BizPartnerCheck

Team 05 · Software Engineering and Project Management · IMC Krems · Practical Projects 2026/27

BizPartnerCheck is a multi-tenant web service that automates the due-diligence checks an Austrian construction company must run before contracting a business partner (VAT number, fake-company list, HFU list, company register, business licenses) and stores every check as evidence.

- **Requirements:** [SRS](docs/SRS.md) (combined team version; the current version is at the top); changes follow REQ-CM-001 and are recorded in its Revision History
- **Backlog:** Jira project [SCRUM](https://sepmimc.atlassian.net/jira/software/projects/SCRUM/boards/1)
- **AI agent instructions:** [AGENTS.md](AGENTS.md)

## Status

The Django skeleton and CI are in place (**SCRUM-17**). The app is deployed to **Render**, with the database on **Neon** and email through **Brevo** (decided in **SCRUM-42**); see [Deployment](#deployment) for the one-time setup.

Organizations can register (**SCRUM-21**). The organization's own VAT number is checked with VIES at registration (**SCRUM-52**, REQ-FUNC-004): a number VIES reports invalid is rejected, and if VIES can't be reached the organization is registered anyway and marked "VAT unverified", which the Super Admin can filter for under `/admin/` → Organizations. And `POST /api/v1/checks` checks a partner by its VAT number, optionally with its company name (**SCRUM-24**, **SCRUM-93**, see [API](#api)). Users create, list and revoke API tokens on the **API tokens** page (`/tokens/`) or through `/api/v1/tokens` (**SCRUM-72**), and every API call can authenticate with one as a Bearer token (**SCRUM-71**), with at most 30 checks per minute per user across all tokens and the web form (**SCRUM-94**).

Review Users and Org Admins see their organization's stored checks on the **Checks** page (`/checks/`), filtered by date range (UTC days, both inclusive), VAT number, company name (the typed one or the name VIES registered, so checks started with only a VAT number are found too), requesting user and result (any check, or one chosen check), sorted by clicking a column header and paged 50 at a time (**SCRUM-89**, REQ-FUNC-052). The request ID opens the detail page (`/checks/<id>/`) with every stored field and who made the request (**SCRUM-90**, REQ-FUNC-054). The filtered list can be exported as one report, as a printable page or JSON, also through `GET /api/v1/checks` (**SCRUM-91**, REQ-FUNC-053, see [API](#api)). Request Users see only the checks they started themselves – on the **Checks** page (titled "My checks"), in the report, on the detail page and through `GET /api/v1/checks` and `GET /api/v1/checks/{id}` (**SCRUM-92**, REQ-FUNC-055).

For the operator, every log line is JSON with a request ID (returned as `X-Request-Id`) and the organization ID, and secrets are removed (REQ-OBS-001). `GET /api/v1/health` shows the database and each source with success and timeout counts of the last 24 h (REQ-OBS-002). Two failed syncs in a row, or more than 5 % 5xx answers in 15 minutes (from 20 requests on), email the team (REQ-OBS-003). An external monitor watches uptime (REQ-AVAIL-001). Setup and retention: [docs/observability.md](docs/observability.md). The load tests for REQ-PERF-001 and REQ-PERF-004 are in `loadtest/` ([docs/load-test.md](docs/load-test.md)), and the capacity analysis for 20,000 organizations is [docs/capacity.md](docs/capacity.md) (REQ-PERF-005).

The Super Admin manages organizations under `/admin/` → Organizations (**SCRUM-35**, REQ-FUNC-014): the list shows each organization's registration date and number of checks, and the actions *Deactivate* and *Reactivate* switch an organization off and on. While it is deactivated, its users can't log in, open sessions end on the next click and its API tokens get `401`; nothing is deleted, so reactivating brings it all back. Deleting an organization deletes its users, their tokens, its invitations and all its check requests. The Super Admin never sees what a check request contains (REQ-FUNC-063): there is no admin page for check requests, and the delete page shows only how many records go.

Org Admins delete old checks completely (**SCRUM-103**, REQ-FUNC-060, REQ-COMP-002): on the **Checks** page they tick checks and click *Delete selected checks*, or enter a UTC date range under *Delete old checks* (one date is enough, e.g. only the end date for "everything before"); the detail page has *Delete this check*. A confirmation page then shows how many checks from which dates would go (if that number has changed by the time the admin confirms, nothing is deleted and the page comes again with the new numbers); only after confirming are the requests and all their results deleted from the database, and they answer 404 from then on. Only the own organization's checks can be deleted; a selected ID of another organization answers 404 and deletes nothing. Each deletion leaves exactly one audit entry with who, when, how many and the date range, written in the same transaction (`checks/deletion.py`). Deleting is the only change a stored check allows; `save()`, `update()` and `bulk_update()` still refuse (REQ-FUNC-051). Through the API: [`DELETE /api/v1/checks/{id}`](#delete-apiv1checksid--delete-a-stored-check-completely).

Org Admins see who did what in their organization on the **Audit log** page (`/audit/`), newest first, filtered by UTC date range, action, acting user and what an action concerns (a member's email or a token's name), 50 per page (**SCRUM-34**, REQ-FUNC-061, REQ-FUNC-062). It records logins (successful and failed, also for deactivated accounts), registering the organization, invitations, members joining, role and name changes, deactivating, reactivating and deleting members (also when the Super Admin does it under `/admin/`), creating and revoking API tokens, every call under `/api/` except the public health check with method, path, status and token (also rejected calls, and calls with a revoked token, which count for the token owner's organization) and deleted checks (count and date range). Entries never hold passwords, token values, query strings, request bodies or what a check contained, and they can't be changed (REQ-SEC-007). Actions that belong to no organization – the Super Admin's own logins, a failed login or an API call matching no account – are stored without an organization and shown to nobody in the app. The code is in the `audit` app; `audit/log.py` is the one place that writes entries.

Every page links a privacy notice (`/privacy/`) and an Impressum (`/impressum/`) in its footer, also the error pages and `/admin/` (REQ-COMP-001); the operator's name, address and email come from the `LEGAL_*` variables. The database is backed up daily into Neon branches kept for about 7 days, deploys run without downtime and can be rolled back in Render within minutes (REQ-AVAIL-002, REQ-AVAIL-003): see [docs/operations.md](docs/operations.md). The OWASP Top 10 review is in [docs/owasp-top10.md](docs/owasp-top10.md) (REQ-SEC-008).

## Run it locally

You need Python 3.14, PostgreSQL and git.

### Ubuntu

```bash
sudo apt install git python3-venv python3-pip postgresql
sudo -u postgres createuser --createdb "$USER"
createdb bizpartnercheck
```

One-time setup in the repository folder:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt
cp .env.example .env
python manage.py migrate
python manage.py createcachetable
python manage.py create_superadmin you@example.com
```

### Windows

1. Install Python 3.14 and git in PowerShell:
   ```powershell
   winget install --id Python.Python.3.14 --exact
   winget install --id Git.Git --exact
   ```
2. Install PostgreSQL 18 with the installer from https://www.postgresql.org/download/windows/ (winget's download is often refused by the installer's server). Choose a password for the `postgres` user and remember it; keep port 5432 and the other defaults; Stack Builder isn't needed.
3. Create the database; it asks for the `postgres` password:
   ```powershell
   & "C:\Program Files\PostgreSQL\18\bin\createdb.exe" -U postgres bizpartnercheck
   ```
4. Allow PowerShell to run the virtual environment's activation script (once per Windows account):
   ```powershell
   Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
   ```

One-time setup in the repository folder:

```powershell
py -3.14 -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt -r requirements-dev.txt
Copy-Item .env.example .env
```

Open `.env` and change the `DATABASE_URL` line to use your `postgres` password (Windows PostgreSQL needs a password, unlike the Ubuntu setup):

```
DATABASE_URL=postgres://postgres:YOUR_PASSWORD@localhost:5432/bizpartnercheck
```

If the password contains `%`, `@`, `:`, `/` or `#`, write them as `%25`, `%40`, `%3A`, `%2F` and `%23`. Then:

```powershell
python manage.py migrate
python manage.py createcachetable
python manage.py create_superadmin you@example.com
```

In every new terminal, run `.venv\Scripts\Activate.ps1` in the repository folder first. The commands below work on both systems, except that Windows PowerShell 5 doesn't understand `&&`: run the CI checks there as `ruff check .; ruff format --check .; pytest`.

### Both systems

`createcachetable` creates the table Django's cache lives in. Nothing uses the cache at the moment (the failed-login counter has its own table since **SCRUM-54**), but the setup keeps the command until the team decides to drop it. Run it once per database; on Render, `build.sh` does it on every deploy.

`create_superadmin` prints a one-time password. Log in at http://localhost:8000/admin/ and choose a new one. The command refuses to run if a Super Admin already exists.

After that, one command starts the app:

```bash
python manage.py runserver
```

Before you push, run the same checks as CI:

```bash
ruff check . && ruff format --check . && pytest
```

Emails sent by the app (invitations) are printed in the `runserver` terminal unless `EMAIL_HOST` is set.

Login: users log in through Keycloak (see [Keycloak](#keycloak) below), so you need a Keycloak running to log in as anyone but the Super Admin. The Super Admin logs in with a password at `/admin/`, which is locked for 15 minutes after 5 failed attempts. A session ends after 8 hours without activity.

### Keycloak

Keycloak owns user accounts: sign-up, passwords, email verification, password reset and lockout. The app talks to it through OpenID Connect (`mozilla-django-oidc`) and creates its own user record, matched by email address, on the first login. A new user then registers an organization or opens an invitation link. Only accounts whose email Keycloak has verified can log in; staff accounts (the Super Admin) can't log in through Keycloak, only at `/admin/`.

The realm is set up from [`keycloak/bizpartnercheck-realm.json`](keycloak/bizpartnercheck-realm.json) on Keycloak's first start: user registration with email verification, password reset, a minimum password length of 8, lockout for 15 minutes after 5 failed logins (REQ-SEC-004), and the `bizpartnercheck` client. Its pages come in English and German: the app sends its current language with every login (`ui_locales`). Emails (verification, password reset) use the language stored on the Keycloak account: the one the user signed up in, or the one picked in the language menu on Keycloak's login page. That stored language also wins over the app's language on Keycloak's pages. Accounts created before German was switched on have none stored and get English emails until the user picks a language there. The file reads two environment variables, which must be set before the first start: `APP_URL` (the app's address without a trailing slash) and `KEYCLOAK_CLIENT_SECRET` (the same value as in the app's `.env`). Once the realm exists, Keycloak skips the import, so later changes are made in its admin console.

Run Keycloak locally in development mode, with Docker (in this folder; in PowerShell replace `$(pwd)` with `${PWD}`):

```bash
docker run -p 8080:8080 -e KC_BOOTSTRAP_ADMIN_USERNAME=admin -e KC_BOOTSTRAP_ADMIN_PASSWORD=admin -e APP_URL=http://localhost:8000 -e KEYCLOAK_CLIENT_SECRET=local-dev-secret -v "$(pwd)/keycloak:/opt/keycloak/data/import" quay.io/keycloak/keycloak:26.8 start-dev --import-realm
```

or without Docker: install Java 21, download and unpack the Keycloak 26.8 zip from https://www.keycloak.org/downloads, copy `keycloak/bizpartnercheck-realm.json` into its `data/import` folder, set the same four environment variables and run `bin/kc.sh start-dev --import-realm` (`bin\kc.bat` on Windows).

Then put `KEYCLOAK_CLIENT_SECRET=local-dev-secret` in your `.env`. Locally there's no email server, so Keycloak can't send verification emails: create test users at http://localhost:8080/admin/ (log in as `admin` / `admin`, switch to the `bizpartnercheck` realm, Users → Add user, switch on *Email verified*, then set a password on the Credentials tab).

### Environment variables

`settings.py` reads a local `.env` file if it exists; real environment variables take precedence. On the host, set them in its secret settings.

| Variable | Required | Default | Purpose |
|---|---|---|---|
| `DJANGO_DEBUG` | no | `false` | `true` only on your own machine. Off means HTTPS only, HSTS and secure cookies. |
| `DJANGO_SECRET_KEY` | when debug is off | dev key | Long random string; different per environment. |
| `DJANGO_ALLOWED_HOSTS` | when debug is off | – | Comma-separated domain names, e.g. `bizpartnercheck.example.com`. |
| `DATABASE_URL` | no | `postgres:///bizpartnercheck` | `postgres://user:password@host:port/name`; options such as Neon's `?sslmode=require` are passed to PostgreSQL. |
| `EMAIL_HOST` | no | – | SMTP server; if empty, emails go to the console. |
| `EMAIL_PORT` | no | `587` | SMTP port (STARTTLS). |
| `EMAIL_HOST_USER` / `EMAIL_HOST_PASSWORD` | with `EMAIL_HOST` | – | SMTP login. |
| `DEFAULT_FROM_EMAIL` | no | `BizPartnerCheck <noreply@localhost>` | Sender of outgoing emails. |
| `DJANGO_LOG_LEVEL` | no | `INFO` | Log level. Log lines are always JSON (REQ-OBS-001, [docs/observability.md](docs/observability.md)). |
| `ALERT_EMAILS` | no | – | Comma-separated addresses that get alert emails (REQ-OBS-003). If empty, alerts are only logged and listed under `/admin/` → Alerts. |
| `WEB_CONCURRENCY` | no | `2` | gunicorn processes (`gunicorn.conf.py`; gunicorn reads it from the environment, not from `.env`). `4` on a 2 GB instance for the load targets during a source outage ([docs/capacity.md](docs/capacity.md)). |
| `GUNICORN_THREADS` | no | `8` | Threads per gunicorn process; each serves one request at a time. |
| `KEYCLOAK_REALM_URL` | no | `http://localhost:8080/realms/bizpartnercheck` | The Keycloak realm users log in through. |
| `KEYCLOAK_CLIENT_ID` | no | `bizpartnercheck` | Client ID of the app in that realm. |
| `KEYCLOAK_CLIENT_SECRET` | when debug is off | – | Secret of the `bizpartnercheck` client; the same value Keycloak got as `KEYCLOAK_CLIENT_SECRET` when it imported the realm. |
| `FIRMENBUCH_API_KEY` | for the Firmenbuch check | – | JustizOnline API key for the Firmenbuch web service (operator credential, C8). Without it `inCompanyRegister` is UNKNOWN / SOURCE_UNAVAILABLE. Never commit it. |
| `LEGAL_OPERATOR_NAME` | in production | – | Operator shown in the Impressum and as controller in the privacy notice (REQ-COMP-001). |
| `LEGAL_OPERATOR_ADDRESS` | in production | – | Postal address of the operator; write line breaks as `\n`. |
| `LEGAL_CONTACT_EMAIL` | in production | – | Contact address for legal and privacy questions. |
| `GISA_API_KEY` | for the GISA check | – | API key for GISA's public interface V2 (operator credential, C8; issued on gisa.gv.at with ID Austria, expires after one year). Without it `inBusinessLicenseRegister` is UNKNOWN / SOURCE_UNAVAILABLE. Never commit it. |
| `GISA_DETAILS_PER_MINUTE` | no | 200 / `WEB_CONCURRENCY` (100) | `GetGewerbeV2` calls per minute, retries included, one app process may make. GISA allows 200 per minute per key and the count is kept per process, so the default gives each process its share. Set it only with several instances: 200 / (instances × `WEB_CONCURRENCY`). |

### Test names and SRS requirement IDs

SRS Section 4 asks for one verification record per requirement. In this repository the tests are those records, so every test says which requirement it verifies (SCRUM-55):

- Put the requirement ID(s), written exactly as in the SRS (`REQ-SEC-004`), at the start of the test's docstring. If one test verifies several requirements, list them all, separated by commas.
- A test function whose name carries the ID (`test_req_func_031_...`) still needs the ID in its docstring, because a search for `REQ-FUNC-031` does not match the lower-case name.

```python
def test_lock_ends_after_15_minutes(client, admin, monkeypatch):
    """REQ-SEC-004: a locked account can log in again after 15 minutes."""
```

To see which tests verify a requirement, search the tests for its ID. A search with no hit means no test verifies it yet:

```bash
grep -rn "REQ-SEC-004" tests/
```

In PowerShell: `Select-String -Path tests\*.py -Pattern "REQ-SEC-004"`.

To list every requirement ID from the SRS that no test mentions (many are verified by inspection, demonstration or analysis, not by a test), in Ubuntu or Git Bash:

```bash
grep -o "REQ-[A-Z]*-[0-9]*" docs/SRS.md | sort -u | while read id; do grep -rqF "$id" tests/ || echo "$id"; done
```

`tests/test_traceability.py` runs in CI and fails if a test names no requirement ID or names one that does not exist in `docs/SRS.md`.

### German and English texts

The app is in English and German (REQ-INT-001). Write every text a user sees in English, wrapped for translation: `{% translate "…" %}` or `{% blocktranslate %}…{% endblocktranslate %}` in templates (with `{% load i18n %}`), `gettext` in views and `gettext_lazy` in form labels. Then add the German text to `locale/de/LC_MESSAGES/django.po` and compile it:

```bash
python manage.py compile_translations
```

Commit both `django.po` and `django.mo`. The command replaces Django's `compilemessages`, which needs GNU gettext. `tests/test_i18n.py` fails if `django.mo` is out of date or a German entry is empty. Role names, result codes and API error codes stay in English.

### Dependencies

Direct dependencies are listed in `requirements.in` (app) and `requirements-dev.in` (tools); `requirements.txt` and `requirements-dev.txt` are the pinned lock files. To add or upgrade a library (agree on it in the team first):

```bash
pip-compile --strip-extras requirements.in
pip-compile --strip-extras requirements-dev.in
pip install -r requirements.txt -r requirements-dev.txt
```

### CI

Every push to `main` and every pull request runs `.github/workflows/ci.yml` against PostgreSQL 18: ruff, formatting, missing migrations, Django's deployment checks and pytest. Only a green build on `main` reaches the `deploy` job, which triggers a deploy on Render.

Reviews before merging are enforced by a branch protection rule on `main` (Settings → Branches): require a pull request with 1 approval and the `test` status check.

## Deployment

Production runs on **Render** (app, Frankfurt), **Neon** (PostgreSQL, EU) and **Brevo** (SMTP email). The free tiers are enough for the course. Render's free web service sleeps when nobody uses it and takes a while to wake up, so open the site a minute before a demo.

A push to `main` deploys only after CI is green: the `deploy` job in `.github/workflows/ci.yml` calls Render's deploy hook, and Render's own auto-deploy is switched off. On each deploy Render runs `build.sh` (install, `collectstatic`, `migrate`, `createcachetable`) and then starts gunicorn. The old version serves until the new one answers `/healthz`, so deploys cause no downtime; a bad deploy is rolled back in Render with one click. Because `migrate` runs while the old version still serves, a migration must not remove, rename or tighten anything the previous version uses. Rollback, the migration rule, backups and restoring are described in [docs/operations.md](docs/operations.md).

### One-time setup

1. **Neon:** create a project in an EU region (e.g. AWS Europe Central, Frankfurt) and copy its connection string. It looks like `postgresql://user:password@ep-….eu-central-1.aws.neon.tech/neondb?sslmode=require`. Both the pooled (`-pooler` in the host) and the direct connection string work: the settings check reused connections and switch off server-side cursors, which Neon's pooler doesn't support.
2. **Brevo:** create an account, verify the sender address (best on a domain the team owns, with Brevo's SPF and DKIM records; mail "from" a Gmail address tends to land in spam) and create an **SMTP key** (Settings → SMTP & API). Note the SMTP login shown there.
3. **Render:** New → Web Service → connect this GitHub repository (an organization owner must allow Render's GitHub app for `SE-and-PM-Team-05`), then:

   | Setting | Value |
   |---|---|
   | Branch | `main` |
   | Region | Frankfurt (EU Central) |
   | Runtime | Python |
   | Build Command | `bash build.sh` |
   | Start Command | `gunicorn config.wsgi:application --bind 0.0.0.0:$PORT` |
   | Instance Type | Free |
   | Health Check Path | `/healthz` |
   | Auto-Deploy | Off (CI triggers deploys) |

   Environment variables (Render → Environment). Never commit these values:

   | Variable | Value |
   |---|---|
   | `DJANGO_SECRET_KEY` | A new random string, e.g. from `python -c "import secrets; print(secrets.token_urlsafe(50))"` |
   | `DJANGO_ALLOWED_HOSTS` | Only needed for an own domain; Render's `onrender.com` address is added automatically from `RENDER_EXTERNAL_HOSTNAME` |
   | `DATABASE_URL` | The Neon connection string from step 1 |
   | `EMAIL_HOST` | `smtp-relay.brevo.com` |
   | `EMAIL_PORT` | `2525` (Render's free plan blocks outgoing traffic on 587; with 587 registration hangs and fails with a 500) |
   | `EMAIL_HOST_USER` / `EMAIL_HOST_PASSWORD` | The Brevo SMTP login and SMTP key from step 2 |
   | `DEFAULT_FROM_EMAIL` | The verified sender, e.g. `BizPartnerCheck <noreply@your-domain>` |
   | `KEYCLOAK_REALM_URL` | `https://<your-keycloak-service>.onrender.com/realms/bizpartnercheck` (step 7) |
   | `KEYCLOAK_CLIENT_SECRET` | The same random string as in the Keycloak service (step 7). Without it the app refuses to start. |
   | `LEGAL_OPERATOR_NAME` / `LEGAL_OPERATOR_ADDRESS` / `LEGAL_CONTACT_EMAIL` | Operator, postal address (line breaks as `\n`) and contact email for the Impressum and the privacy notice. Until they are set, both pages say "Not configured yet." |
   | `ALERT_EMAILS` | The team's addresses for alerts, comma-separated (REQ-OBS-003) |

   The Start Command stays as it is: gunicorn reads `gunicorn.conf.py` (2 processes × 8 threads, JSON logs, 120 s timeout) on its own. The timeout is 120 s because a check from the web form has no time limit for GISA (SCRUM-100): a large builder has about 55 licenses, read 5 at a time in about 10 s, and a hanging GISA is stopped after 100 s (`UNBUDGETED_LIMIT` in `checks/runner.py`). Render itself lets an HTTP response take up to 100 minutes, so it does not cut these requests short (checked 16.12.2026).

   Render reads the Python version from `.python-version`; if the build log shows a different version, also set `PYTHON_VERSION` to the full 3.14 version.
4. **Deploy hook:** Render → the service → Settings → Deploy Hook → copy the URL. In GitHub: repository Settings → Secrets and variables → Actions → New repository secret named `RENDER_DEPLOY_HOOK_URL` with that URL. Without it the `deploy` job only prints a warning.
5. **First deploy:** Render → Manual Deploy → Deploy latest commit (later deploys happen automatically after green CI on `main`). Then open `https://<your-service>.onrender.com/healthz`; it should answer `ok`.
6. **Super Admin:** the free plan has no shell on the server, so create the Super Admin from your own machine against the Neon database. In a terminal in this folder with `.venv` active, set `DATABASE_URL` to the Neon connection string for that terminal only, run `python manage.py create_superadmin you@example.com`, and log in at `https://<your-service>.onrender.com/admin/` with the one-time password it prints.
7. **Keycloak** (SCRUM-76): a second Render web service built from `keycloak/Dockerfile`, with its own database in the same Neon project.
   1. **Neon:** in the project from step 1, create a database named `keycloak` (Databases → New database). Use the **direct** connection (not `-pooler`): Keycloak keeps its own connection pool and doesn't work behind Neon's PgBouncer. Take host, user and password from the direct connection string.
   2. **Client secret:** create one random string, e.g. with `python -c "import secrets; print(secrets.token_urlsafe(32))"`. It goes into both services as `KEYCLOAK_CLIENT_SECRET`.
   3. **Render:** New → Web Service → this repository, then:

      | Setting | Value |
      |---|---|
      | Name | e.g. `bizpartnercheck-auth`; the address becomes `https://<name>.onrender.com` |
      | Language | Docker |
      | Branch | `main` |
      | Root Directory | `keycloak` |
      | Region | Frankfurt (EU Central) |
      | Health Check Path | `/realms/bizpartnercheck` |
      | Auto-Deploy | Off: Keycloak only needs a deploy when its files change; use Manual Deploy then |

      Environment variables:

      | Variable | Value |
      |---|---|
      | `PORT` | `8080` (the port Keycloak listens on) |
      | `KC_HOSTNAME` | `https://<name>.onrender.com` |
      | `KC_DB_URL` | `jdbc:postgresql://<direct Neon host>/keycloak?sslmode=require` |
      | `KC_DB_USERNAME` / `KC_DB_PASSWORD` | User and password from the Neon connection string |
      | `KC_BOOTSTRAP_ADMIN_USERNAME` / `KC_BOOTSTRAP_ADMIN_PASSWORD` | A temporary admin login for the first start; replace it with a permanent admin in the admin console afterwards and remove these two variables |
      | `APP_URL` | `https://<your-service>.onrender.com` (the app from step 3, no trailing slash) |
      | `KEYCLOAK_CLIENT_SECRET` | The string from step 7.2 |

      **Instance type:** Keycloak is a Java server and needs more memory than the app. Render's free instance has 512 MB and sleeps when idle, which makes Keycloak slow to start or fail to start; if the free instance doesn't stay up, use a paid instance with more memory (team decision, SRS OD-10).
   4. **Deploy**, then open `https://<name>.onrender.com/admin/`, log in with the bootstrap admin and switch to the `bizpartnercheck` realm. Under **Realm settings → Email**, enter the Brevo SMTP settings from step 2 (host `smtp-relay.brevo.com`, port `2525`, StartTLS on, the SMTP login and key, and the verified sender as *From*), so Keycloak can send verification and password reset emails. A realm imported before German was added (SCRUM-36) needs it switched on by hand: **Realm settings → Localization**, turn on *Internationalization*, add *Deutsch* to the supported locales and keep *English* as the default.
   5. **App:** in the app service from step 3, set `KEYCLOAK_REALM_URL` and `KEYCLOAK_CLIENT_SECRET` (table above) and deploy it. Test it: open the app, click Register, sign up, open the verification email, and register an organization.
8. **Daily BMF sync** (SCRUM-64): in GitHub, add a repository secret named `DATABASE_URL` with the Neon connection string from step 1 (Settings → Secrets and variables → Actions). Deploy the app first (step 5), so its migrations, including `checks.0002` with the fake-company list and the sync log, are applied on Neon: without those tables the sync crashes before it can write a sync log row. Then start the first import by hand: Actions → **Daily BMF sync** → Run workflow, and check that the run is green and `/admin/` → Sync logs shows a `success` row. Until it has run once, the fake-company check answers `UNKNOWN`.
9. **Monitoring** (REQ-OBS-001, REQ-OBS-003, REQ-AVAIL-001), details in [docs/observability.md](docs/observability.md):
   - GitHub organization → Settings → Actions → General → *Artifact and log retention*: `30` days (default 90; REQ-OBS-001 allows at most 30). Render keeps logs for 7 days on the Hobby plan.
   - Repository secrets `ALERT_EMAILS`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD` and `DEFAULT_FROM_EMAIL` (the Brevo values from step 2), so a second failed sync in a row emails the team.
   - UptimeRobot (free): an HTTP(s) monitor on `https://<your-service>.onrender.com/healthz` every 5 minutes, alerting the team, plus a status page. Use `/healthz`, not `/api/v1/health`: a check that touched the database every 5 minutes would use up Neon's free compute. The monitor also keeps the free Render service awake around the clock, which uses about 730 of the workspace's 750 free hours, so Keycloak can't run on a free instance in the same workspace (OD-10).

10. **Daily database backup:** in GitHub, add the repository secret `NEON_API_KEY` (a Neon API key) and the repository variable `NEON_PROJECT_ID`, then run Actions → **Daily database backup** once by hand. Details and the restore test: [docs/operations.md](docs/operations.md#backups-req-avail-003).

### Daily BMF sync

`.github/workflows/sync-bmf.yml` runs `python manage.py sync_bmf` every day at 03:17 UTC, straight against the Neon database (REQ-FUNC-070). The job downloads the BMF list of sham companies, replaces the stored list in one transaction and writes one row to the sync log, which the Super Admin sees under `/admin/` → Sync logs (REQ-FUNC-072).

- **A failed run** (BMF unreachable, a changed page layout, a list less than half as long as the last one) changes nothing: checks keep using the last good copy, the sync log gets a `failed` row with the reason, and the run turns red in GitHub Actions. GitHub emails a failed scheduled run to whoever last changed the workflow's `cron` line. After 48 h without a successful run, fake-company results carry `stale: true` (REQ-FUNC-073).
- **A much shorter list** is rejected on purpose, because it usually means a broken download. If BMF really did shorten the list, run `python manage.py sync_bmf --allow-shrink` once from your own machine against the Neon database, as in step 6.
- **Settings:** the job sets placeholder values for `DJANGO_SECRET_KEY` and `KEYCLOAK_CLIENT_SECRET`, because `config/settings.py` refuses to load without them when debug is off; the import serves no web requests and logs nobody in. If a later change makes another setting required, add a placeholder to `sync-bmf.yml` too: `tests/test_sync_workflow.py` loads the settings with exactly the workflow's variables and fails otherwise.
- **By hand:** the Super Admin can start a run at any time with **Start BMF sync now** on `/admin/` → Sync logs (REQ-FUNC-074). It is the same run as the daily job, without `--allow-shrink`, and adds its own row to the log.
- **People of the listed companies** (SCRUM-39): after the BMF import the same workflow runs `python manage.py sync_listed_people`, also when the import failed. It reads the Firmenbuch extract of every listed company with an FN (about 1,100, 5 at a time, a few minutes) and stores the natural persons with a current function and their role, never their date of birth (`ListedCompanyPerson`, REQ-FUNC-080). It needs the repository secret `FIRMENBUCH_API_KEY` (the operator's JustizOnline key); without it the run fails with `NOT_CONFIGURED` and the findings only use the persons the BMF list names itself. An extract that can't be read keeps its people from the last good copy; if more than half can't be read, the run fails and nothing changes. Both runs write their own sync log row (`BMF` and `LISTED_PEOPLE`), and two failed runs in a row raise an alert (REQ-OBS-003). Listed companies without an FN can't be looked up (the Firmenbuch has no VAT search).
- **Locally**, `python manage.py sync_bmf` fills your own database with the real list, and `python manage.py sync_listed_people` (with `FIRMENBUCH_API_KEY` set) the people of the listed companies.
- GitHub only runs scheduled workflows from `main`, and it pauses them after 60 days without a commit in a public repository. Re-enable the workflow under Actions if that happens.

## API

All endpoints live under `/api/v1/` and answer in JSON. Times are UTC in ISO 8601.

- **Full description:** [docs/openapi.json](docs/openapi.json) (OpenAPI 3.1, REQ-INT-015), also served at `GET /api/v1/openapi.json` with a token or login. It can be opened in any OpenAPI viewer, e.g. pasted into editor.swagger.io. `tests/test_openapi.py` fails when a route under `/api/` is missing from it, so add a new route there in the same pull request.
- **Changes:** [docs/api-changelog.md](docs/api-changelog.md) (semantic versioning, REQ-CM-002).
- **Data sources:** one integration note per source in [docs/sources/](docs/sources/) (owner, fields, access, error cases, terms of use; REQ-INT-016): [VIES](docs/sources/vies.md), [BMF](docs/sources/bmf.md), [HFU](docs/sources/hfu.md), [Firmenbuch](docs/sources/firmenbuch.md), [GISA](docs/sources/gisa.md).

### Authentication

Every endpoint needs an API token or a logged-in web session (REQ-INT-011).

- **API token (for your software):** create one on the **API tokens** page (`/tokens/`) and send it in every call as `Authorization: Bearer <token>`. No CSRF token and no cookies are needed. The call runs as the token's owner, with the owner's roles at the moment of the call (REQ-FUNC-021): a token of a user without the Request User role gets 403 on `POST /api/v1/checks`, and removing a role takes effect on the next call.
- **Web session (for trying things in the browser):** log in and send the CSRF token in the `X-CSRFToken` header for `POST` and `DELETE`.

The token is checked against the database on every call, so a revoked or expired token, or a token of a deactivated or deleted user, gets **401 `INVALID_TOKEN`** on the very next call (REQ-FUNC-023 asks for 60 s). The answer is the same for every reason, with the header `WWW-Authenticate: Bearer error="invalid_token"`. If the `Authorization` header is sent, it alone decides: a bad token is 401 even if the caller is also logged in. Tokens work only under `/api/`; they never log anybody into the web pages. The first 8 characters shown in the token list are not enough to authenticate.

Every call under `/api/`, including rejected ones, is recorded in the organization's audit log with method, path (without the query string), status and the token's name (REQ-FUNC-061); bodies and token values are never stored.

```bash
curl -X POST https://<your-service>.onrender.com/api/v1/checks \
  -H "Authorization: Bearer $BPC_TOKEN" -H "Content-Type: application/json" \
  -d '{"vatNumber": "ATU12345678", "companyName": "Muster Bau GmbH"}'
```

### Rate limit

Each user may start **30 checks per minute** (REQ-SEC-003, SCRUM-94), counted together over all their tokens, API calls with a web session and the web form. Only accepted check requests count: invalid input (400) doesn't use up the quota, and other API calls (e.g. `/api/v1/tokens`) aren't limited. The minute starts with the first check after the previous minute ended. It is a fixed window, as the SRS describes it. Every answer to `POST /api/v1/checks` with valid input carries the remaining quota:

| Header | Meaning |
|---|---|
| `X-RateLimit-Limit` | `30` |
| `X-RateLimit-Remaining` | Checks left in the current minute |
| `X-RateLimit-Reset` | Seconds until the current minute ends |

The 31st check within the minute gets **429 `RATE_LIMIT_EXCEEDED`** with `Retry-After` (seconds); on the web form it shows a message saying when to try again. No check runs and nothing is stored (UC-04, 4a). Refused checks don't count, so waiting `Retry-After` seconds is always enough.

The count is kept on the user's database row and changed by one atomic `UPDATE` (`accounts/rate_limit.py`), so it is exact even when several app processes serve the same user.

### `POST /api/v1/checks` – check a business partner

Runs every registered check: `vatValid` and `nameMatchesVat` (VIES), `listedAsFakeCompany` (BMF), `onHfuList` (HFU), `inCompanyRegister` (Firmenbuch), and `inBusinessLicenseRegister` (GISA) (REQ-FUNC-030…039). VIES runs first and HFU alongside it; the Firmenbuch then searches by the FN, else by the name VIES returned; BMF and GISA run last and also get the FN the Firmenbuch found, so GISA searches by it when no FN was given (SCRUM-96). So a VAT number alone is enough for the Firmenbuch and GISA checks, as long as VIES returns a name. Every accepted request is **stored** as evidence, atomically with all its results (REQ-REL-004); `requestId` is its ID. Stored requests cannot be changed, only deleted as a whole (REQ-FUNC-051): `save()`, `QuerySet.update()` and `bulk_update()` refuse, and there is no admin page or API route that edits them. Partners are never re-checked automatically, not after a sync and not over time; a re-check is a new request (REQ-FUNC-040, REQ-FUNC-041). Invalid or rejected calls store nothing.

`inBusinessLicenseRegister` lists every license of the partner with its code, trade, status (`active`, `ended`, `dormant`) and responsible person; you judge whether they fit the work (customer decision 03.12.2026, SCRUM-100). There is no automatic check of required license codes any more: `hasRequiredLicenses` and the `requiredLicenseCodes` input were removed (a `requiredLicenseCodes` field that is still sent is ignored; see [docs/api-changelog.md](docs/api-changelog.md)). An API call keeps GISA's 8 s budget: if a large builder's licenses can't all be read in that time, the result is `UNKNOWN` / `NO_DETAILS_FOUND` with the licenses listed from GISA's search alone, never a result from a partial list. The web form has no such limit.

**Authentication:** an API token or web session (see [Authentication](#authentication)) of a user with the Request User role. With a token, `requestedBy.tokenName` in the answer and in the stored request is the token's name (never its value); with a web session it is `null`.

Request body:

| Field | Required | Example | Notes |
|---|---|---|---|
| `vatNumber` | yes | `"ATU 123 456 78"` | Any EU VAT number with its country prefix (Greece: `EL`). Spaces, dots and dashes are removed, letters upper-cased, then the format is checked per country (`accounts/validators.py`). |
| `companyName` | no | `"Muster Bau GmbH"` | If given, compared with the name registered in VIES. If left out (or blank), `nameMatchesVat` is `NOT_APPLICABLE` but still reports the registered name in `details.registeredName`, and the fake-company check matches by VAT number and FN only (**SCRUM-93**). |
| `companyRegisterNumber` | no | `"123456a"` | Austrian FN: up to 6 digits and a check letter. Leading zeros don't count (`088983h` is the same FN as `88983h`, SCRUM-99). The last letter is a check letter calculated from the digits: if it doesn't fit, the Firmenbuch rejects the FN as invalid, and `inCompanyRegister` is FALSE ("not registered"), as for an FN that doesn't exist. |
| `address`, `reference` | no | `"PO-4711"` | Free text; `reference` is your own reference and is echoed back. |

Response (shortened):

```json
{
  "requestId": "c1f0a7e2-5d1b-4b7e-9a10-3e2f6b8d9c41",
  "receivedAt": "2026-11-02T09:42:09Z",
  "completedAt": "2026-11-02T09:42:10Z",
  "organization": "Beispiel Bau GmbH",
  "requestedBy": { "user": "Anna Beispiel", "channel": "api", "tokenName": null },
  "partner": { "companyName": "Muster Bau GmbH", "vatNumber": "ATU12345678" },
  "checks": [
    { "check": "vatValid", "result": "TRUE", "source": "VIES", "dataTimestamp": "2026-11-02T09:42:09Z",
      "details": { "registeredAddress": "HAUPTSTRASSE 1, 3500 KREMS" } },
    { "check": "nameMatchesVat", "result": "TRUE", "source": "VIES", "dataTimestamp": "2026-11-02T09:42:09Z",
      "details": { "registeredName": "MUSTER BAU GMBH" } }
  ],
  "findings": [],
  "allChecksPassed": true,
  "disclaimer": "Informational only; …"
}
```

`partner` echoes the optional fields only when they were sent, so a check with only a VAT number answers with `"partner": { "vatNumber": "ATU12345678" }`.

With `Accept: text/html` the same call returns a printable HTML page with every field of the JSON response (REQ-FUNC-046; template `templates/checks/result.html`). JSON stays the default, also for `Accept: */*`. Error responses are always JSON.

`allChecksPassed` is a convenience summary, not a decision (REQ-FUNC-047). It is `true` only if every applicable check has its expected value: `TRUE`, except `listedAsFakeCompany`, where `FALSE` is expected. `NOT_APPLICABLE` checks and the informational `onHfuList` are ignored, and any `UNKNOWN` makes it `false`. The rule is `all_checks_passed` in `checks/results.py`. The value is stored with the request when it is created (`CheckRequest.all_checks_passed`, SCRUM-90), so a later change of the rule never changes what an old request shows (REQ-FUNC-051); requests stored before that have no stored value and show `–`. A list-based result from an out-of-date list (`stale: true`) still counts: it is the answer from the last good copy, and the `stale` flag next to it shows how old the list is (REQ-FUNC-073).

`findings` lists the **person-based risk findings** (REQ-FUNC-080, SCRUM-39): people behind the partner who are also linked to a company on the BMF list of sham companies. The partner's people are the natural persons with a current function in its Firmenbuch extract (managers, shareholders, …) and the persons responsible for its GISA licenses, taken only when the register found the partner for sure (by FN, or one company by name in the Firmenbuch; never from an `AMBIGUOUS_MATCH` or a GISA search by name). They are compared with the people in the Firmenbuch extracts of the listed companies (synced daily, see [Daily BMF sync](#daily-bmf-sync)) and with the persons the BMF list names itself (sole traders). The partner's own entry on the list is left out; that is `listedAsFakeCompany`. Names are compared by `checks/people.py` (case, titles and word order ignored), so each finding says `"matchedBy": "name"`: you decide whether it is the same person. A finding names the person, their role at the partner (`role`, `roleSource`) and the evidence: the listed company, the person's role there (`linkedAs`, or `listedPerson`), where the link comes from (`linkSource`) and the time of that sync (`dataTimestamp`). Findings are **separate from the checks, never a score, and never change `allChecksPassed`** (REQ-FUNC-082). `[]` means none were found; requests stored before SCRUM-39 have no `findings`. The people of the partner are never stored, only those of a finding (REQ-COMP-001). The result page shows them under **Risk findings**.

In the browser, Request Users start a check from **New check** in the menu (`/checks/new`, UC-05). The form has the same fields as the API body, goes through the same validation and check service (`run_and_store` in `checks/views.py`, REQ-FUNC-042) and then redirects to the stored request's detail page, so reloading it never runs the check again. It is stored with `channel` `web`. A check from the form has no time limit for GISA, so every license of a large builder is read (REQ-INT-013, SCRUM-100); after submit the form shows a "checking" message and disables the button until the result page loads (`static/js/check-form.js`).

Each `result` is `TRUE`, `FALSE`, `UNKNOWN` (with `reason`: `SOURCE_UNAVAILABLE` or `NO_DETAILS_FOUND`) or `NOT_APPLICABLE`. `UNKNOWN` is never a pass or a fail. If VIES is down, the call still returns **200** with both checks `UNKNOWN / SOURCE_UNAVAILABLE`; VIES gets at most 8 s including one retry.

Errors return `{"error": {"code": "…", "message": "…", "fields": {…}}}`:

| Status | `code` | When |
|---|---|---|
| 400 | `INVALID_INPUT` | Missing or malformed field; `fields` names each one. VIES is not called. |
| 400 | `INVALID_JSON` | Body is not JSON. |
| 401 | `NOT_AUTHENTICATED` | No `Authorization` header and not logged in. |
| 401 | `INVALID_TOKEN` | The Bearer token is unknown, revoked or expired, its owner is deactivated, or the header is not `Bearer <token>`. |
| 403 | `PERMISSION_DENIED` | User lacks the Request User role. |
| 403 | `CSRF_FAILED` | Session call without `X-CSRFToken` header. |
| 405 | `METHOD_NOT_ALLOWED` | Anything other than POST. |
| 429 | `RATE_LIMIT_EXCEEDED` | More than 30 checks in a minute by this user (all tokens and the web form together); see [Rate limit](#rate-limit). Nothing is stored. |
| 500 | `INTERNAL_ERROR` | Unexpected error on our side, e.g. the request could not be stored; nothing is stored then. Details only in the server log. |

**Try it locally:** log in at http://localhost:8000/ (through Keycloak) with a Request User, open the browser console on that page and run:

```js
fetch("/api/v1/checks", {
  method: "POST",
  headers: { "Content-Type": "application/json",
             "X-CSRFToken": document.cookie.match(/csrftoken=([^;]+)/)[1] },
  body: JSON.stringify({ vatNumber: "ATU 123 456 78", companyName: "Muster Bau GmbH" }),
}).then(r => r.json()).then(console.log);
```

This calls the real VIES service. The tests never do; they mock VIES. How VIES is used is documented in [docs/sources/vies.md](docs/sources/vies.md).

### `GET /api/v1/checks` – all stored checks as one report

Returns every stored check request of your organization that matches the filters, in one call and without paging (REQ-FUNC-053, SCRUM-91). Review Users and Org Admins get every check of the organization; Request Users get only the checks they started themselves (REQ-FUNC-055, SCRUM-92), and `scope` in the answer says which (`organization` or `own`). Users without one of these roles get 403 `PERMISSION_DENIED`. It never contains another organization's checks.

| Parameter | Meaning |
|---|---|
| `from`, `to` | Date range of `receivedAt` as `YYYY-MM-DD`, UTC days, both inclusive |
| `vatNumber` | Part of the VAT number; normalized like the check input (`atu 123` → `ATU123`) |
| `companyName` | Part of the typed company name or of a name a source registered (`details.registeredName`), case-insensitive |
| `requestedBy` | Part of the requesting user's name or email address |
| `check`, `result` | Requests where at least one check has this result (`TRUE`, `FALSE`, `UNKNOWN`, `NOT_APPLICABLE`); with `check`, only that check counts. `check` needs `result`: alone it is a 400 with the error under `check` |
| `sort` | `received`, `vat`, `name` or `user`, with a leading `-` for descending; default `-received` (newest first). Any other value is a 400 with the error under `sort` |

An unknown parameter or an invalid value – including `check` without `result` and an unknown `sort` key – gets **400 `INVALID_INPUT`** with the field errors under the parameter names (SCRUM-98). The web report at `/checks/report` and its JSON download answer the same way; only the Checks page itself ignores an unknown `sort` (newest first), so old bookmarks still open it. The answer holds `generatedAt`, `organization`, `scope`, the `filters` that were applied (normalized), `sort`, `count`, the `requests` (each in the shape of the `POST` response, with the `allChecksPassed` stored at the time) and the `disclaimer`. With `Accept: text/html` the same report comes as a printable page.

```bash
curl "https://<your-service>.onrender.com/api/v1/checks?from=2026-11-01&to=2026-11-30&result=UNKNOWN" \
  -H "Authorization: Bearer $BPC_TOKEN"
```

In the browser, the **Checks** page links its current filters to the same report as a printable page and as a JSON download (`/checks/report`, `?format=json`). 1,000 stored requests load within 2 s (REQ-PERF-003, `tests/test_check_report.py`).

### `GET /api/v1/checks/{id}` – one stored check

Returns one stored check request in the shape of the `POST` response, with the stored `allChecksPassed` and the disclaimer (SCRUM-92). Review Users and Org Admins can read every check of their organization, Request Users only their own (REQ-FUNC-055). A check of another organization, a colleague's check for a plain Request User and an unknown ID all get the same **404 `NOT_FOUND`** (REQ-FUNC-013). With `Accept: text/html` it comes as the printable result page. Stored checks can't be changed: `PUT`, `PATCH` and `POST` get **405** with `Allow: GET, DELETE` (REQ-FUNC-051).

```bash
curl https://<your-service>.onrender.com/api/v1/checks/c1f0a7e2-5d1b-4b7e-9a10-3e2f6b8d9c41 \
  -H "Authorization: Bearer $BPC_TOKEN"
```

### `DELETE /api/v1/checks/{id}` – delete a stored check completely

Org Admins delete one check request of their organization with all its results (SCRUM-103, REQ-FUNC-060, REQ-COMP-002). The call itself is the confirmation and answers **204** without a body; afterwards `GET` on the same ID answers 404, and the rows are gone from the database (no soft delete). Other roles get **403 `PERMISSION_DENIED`**; a check of another organization, an unknown ID or one already deleted gets **404 `NOT_FOUND`**. Calls with a web session need the `X-CSRFToken` header. The audit log gets one "Checks deleted" entry with who, when, how many (1) and the date received, never the VAT number, name or results.

```bash
curl -X DELETE https://<your-service>.onrender.com/api/v1/checks/c1f0a7e2-5d1b-4b7e-9a10-3e2f6b8d9c41 \
  -H "Authorization: Bearer $BPC_TOKEN"
```

### `/api/v1/tokens` – manage API tokens

Every user of an organization manages their own tokens; an Org Admin manages all tokens of the organization (SRS Appendix A, REQ-FUNC-020…023). The same rules apply on the web page `/tokens/`. Authentication as described in [Authentication](#authentication). With a Bearer token you can list tokens and revoke them (a token can revoke itself), but not create new ones (`403 PERMISSION_DENIED`): otherwise a leaked token could create replacements that keep working after it is revoked.

| Call | Body | Answer |
|---|---|---|
| `GET /api/v1/tokens` | – | 200 `{"tokens": [...]}`, newest first, revoked ones included |
| `POST /api/v1/tokens` | `name` (required, ≤ 100 characters), `userId` (optional, Org Admin only), `expiresAt` (optional: a date means the end of that day, Vienna time; or an ISO 8601 date and time) | 201 with the token **and its full value in `token`** |
| `DELETE /api/v1/tokens/{id}` | – | 204; revoking twice is harmless |

```json
{
  "id": 7, "name": "ERP prod", "prefix": "bpc_q3V9",
  "owner": { "id": 4, "email": "anna@beispielbau.at", "name": "Anna Beispiel" },
  "createdAt": "2026-11-16T09:00:00Z", "lastUsedAt": null, "expiresAt": null, "revokedAt": null,
  "active": true,
  "token": "bpc_q3V9xL0a…"
}
```

- The value starts with `bpc_`, so secret scanners can recognise a leaked token, followed by 320 random bits (still 300 after the visible first 8 characters); it is stored only as a SHA-256 hash (REQ-SEC-002). `token` appears **only in the `POST` answer**; afterwards no page or response shows more than the first 8 characters (`prefix`, REQ-FUNC-022).
- Tokens never expire unless `expiresAt` is set; it must lie in the future and in 2100 or earlier. Revoking is final.
- Deactivating a user revokes all their tokens; reactivating does not bring them back. Deleting a user deletes their tokens (REQ-FUNC-023).
- Errors use the same format and codes as `/api/v1/checks` (including 401 `INVALID_TOKEN` and 429), plus `404 NOT_FOUND` for a token of another user (unless you are Org Admin) or of another organization (REQ-FUNC-013). Creating a token for another user without the Org Admin role is `403 PERMISSION_DENIED`; the Super Admin has no organization and gets 403.

### `GET /api/v1/health` – status of the database and the sources

Public: no token, no login (REQ-INT-011). It answers `200` with `status` `ok` or `degraded` (a source is failing, has no API key, or its synced list is over 48 h old), or `503` with `down` if the database can't be reached. For each registered source it lists its status, its last call and the calls of the last 24 h: successes, timeouts, errors and calls without an API key. The BMF list also shows its sync log. The sources are not called, and the counts come from the stored checks (REQ-OBS-002). Field reference: [docs/observability.md](docs/observability.md#health-endpoint-req-obs-002).

```bash
curl https://<your-service>.onrender.com/api/v1/health
```

`/healthz` stays the liveness probe for Render and the uptime monitor. It answers `ok` without touching the database.

### Adding a data source

Each source (VIES, BMF, HFU, Firmenbuch and GISA) is one adapter behind a common interface, so a source is added or changed without touching the others (REQ-MAINT-003). Adding one touches only its own module, the registry, its tests and its integration note:

1. Write `checks/sources/<source>.py` with a subclass of `SourceAdapter` (`checks/sources/base.py`):
   - `source`: the name reported in every result, e.g. `"BMF"`; unique.
   - `checks`: the check names it answers, e.g. `("onBmfList",)`; each check belongs to one adapter only.
   - `applies_to(partner)` (optional): return `False` when the source doesn't apply, e.g. non-Austrian partners; its checks are then `NOT_APPLICABLE` (REQ-FUNC-038).
   - `depends_on` and `pass_on(results)` (optional): the sources whose results this one needs, e.g. `("VIES",)`, and the Partner fields its own results give the sources after it (`checks.results.PASSED_ON`, e.g. `vies_name`). It starts once those sources have answered, failed or run out of time (SCRUM-96).
   - `run(partner, deadline)`: return one result per check, built with `self.result(...)` or `self.unknown(...)`. Give up by `deadline` (8 s incl. one retry, REQ-INT-013; for a source the runner gets in `without_budget`, such as GISA for the web form, only the `UNBUDGETED_LIMIT` guard) and `return self.unavailable("TIMEOUT")` or another short error code instead of raising. For a web service, call it with `post_within_budget(url, deadline, ...)` from `checks/sources/http.py`: it retries a timeout, network error or HTTP 5xx once within the budget, giving the first attempt only half of the time left so the retry still fits (REQ-REL-003) and raises `SourceUnavailable(code)` otherwise.
2. Add one instance to `ADAPTERS` in `checks/sources/__init__.py`. The list order is the order of the checks in the response.
3. Add `tests/test_checks_<source>.py` with the source mocked, and `docs/sources/<source>.md` (REQ-INT-016).

The runner (`checks/runner.py`) only knows this interface: it calls all applicable adapters in parallel, except that one with `depends_on` starts after those sources, each with its own budget from its start; if one raises, overruns its budget or returns checks it didn't declare, only that adapter's checks become `UNKNOWN` / `SOURCE_UNAVAILABLE` (REQ-FUNC-039). The registry is checked when the app starts (`checks/sources/registry.py`), so a duplicate source or check name, or sources waiting for each other, fail in CI. Adapters don't import Django, so they can be tried out in a plain Python shell:

```python
import time
from checks.results import Partner
from checks.sources.vies import ViesAdapter

ViesAdapter().run(Partner("ATU12345678", "Muster Bau GmbH"), time.monotonic() + 8)
```

## Data model

The database as an ER diagram (SCRUM-74), generated from the models in `accounts`, `checks`, `audit` and `monitoring`; GitHub draws it. Each table lists its columns with primary keys (PK), foreign keys (FK) and unique columns (UK); a line `A ||--o{ B` means one A has any number of B (`|o` when B's foreign key may be empty). `CheckRequest`, `CheckRequestResult` and `AuditEntry` are immutable evidence: they can't be changed, only deleted as a whole (REQ-FUNC-051, REQ-SEC-007). When a pull request adds or changes a table, run `python manage.py er_diagram --write`, which updates this diagram and the one in the SRS (Appendix H); `tests/test_er_diagram.py` fails in CI until then.

<!-- er-diagram:start (generated by `python manage.py er_diagram --write`; do not edit by hand) -->
```mermaid
erDiagram
    Organization {
        bigint id PK
        varchar name
        text address
        varchar vat_number
        bool is_verified
        timestamp vat_verified_at
        timestamp terms_accepted_at
        timestamp created_at
        bool is_active
    }
    User {
        bigint id PK
        varchar password
        timestamp last_login
        bool is_superuser
        varchar first_name
        varchar last_name
        bool is_staff
        bool is_active
        timestamp date_joined
        varchar email UK
        bigint organization_id FK "nullable"
        bool is_org_admin
        bool is_request_user
        bool is_review_user
        bool must_change_password
        timestamp check_window_started_at
        int check_window_count
    }
    LoginFailure {
        bigint id PK
        varchar email UK
        smallint count
        timestamp last_failed_at
    }
    Invitation {
        bigint id PK
        bigint organization_id FK
        varchar email
        varchar token_hash UK
        bool is_org_admin
        bool is_request_user
        bool is_review_user
        timestamp created_at
        timestamp expires_at
        timestamp accepted_at
        timestamp revoked_at
    }
    ApiToken {
        bigint id PK
        bigint user_id FK
        varchar name
        varchar prefix
        varchar token_hash UK
        bigint created_by_id FK "nullable"
        timestamp created_at
        timestamp last_used_at
        timestamp expires_at
        timestamp revoked_at
    }
    CheckRequest {
        uuid id PK "immutable evidence"
        bigint organization_id FK
        bigint requested_by_id FK "nullable"
        varchar requested_by_name
        varchar channel
        varchar token_name
        varchar vat_number
        varchar company_name
        varchar company_register_number
        text address
        json required_license_codes
        varchar reference
        timestamp received_at
        timestamp completed_at
        bool all_checks_passed
        json findings
    }
    CheckRequestResult {
        bigint id PK "immutable evidence"
        uuid request_id FK
        smallint position
        varchar check_name
        varchar result
        varchar reason
        varchar source
        timestamp data_timestamp
        bool stale
        json details
    }
    FakeCompany {
        bigint id PK
        varchar name
        varchar company_register_number
        varchar vat_number
        text address
        date date_listed
        bool is_person
    }
    ListedCompanyPerson {
        bigint id PK
        varchar company_register_number
        varchar name
        varchar normalized_name
        varchar role
    }
    SyncLog {
        bigint id PK
        varchar source
        timestamp start_time
        timestamp end_time
        varchar outcome
        int number_of_entries
        date feed_timestamp
        text error_message
    }
    AuditEntry {
        bigint id PK "immutable evidence"
        timestamp created_at
        bigint organization_id FK "nullable"
        varchar actor_email
        varchar action
        varchar target
        json details
    }
    Alert {
        bigint id PK
        varchar kind
        timestamp window_start
        timestamp sent_at
        varchar subject
        text body
    }
    Organization |o--o{ User : organization
    Organization ||--o{ Invitation : organization
    User ||--o{ ApiToken : user
    User |o--o{ ApiToken : created_by
    Organization ||--o{ CheckRequest : organization
    User |o--o{ CheckRequest : requested_by
    CheckRequest ||--o{ CheckRequestResult : request
    Organization |o--o{ AuditEntry : organization
```

Django's built-in tables (not drawn): `accounts_user_groups`, `accounts_user_user_permissions`, `auth_group`, `auth_group_permissions`, `auth_permission`, `django_admin_log`, `django_cache`, `django_content_type`, `django_migrations`, `django_session`.
<!-- er-diagram:end -->

## Tech stack

Python + Django (templates, admin, translations, ORM), Keycloak for user login (OpenID Connect via `mozilla-django-oidc`), PostgreSQL, `requests` + `feedparser` for the data sources, pytest + ruff, GitHub Actions for CI, deployment and the daily sync trigger. Hosting: Render (app, Frankfurt), Neon (PostgreSQL, EU), Brevo (SMTP email).

Keep it minimal: add a library only when a requirement needs it, and agree on it in the team first.

## Team

| GitHub | Role |
|---|---|
| @Bohelor | Developer |
| @OrangeElias | Developer |
| @wsci557 | Developer |
| @Maryams2005 | Developer |
| @cheriambanattuantonia-beep | Developer |
| @bgoeschlberger | Lecturer / customer |

## How we work

### Jira keys everywhere
Every piece of work belongs to a Jira work item, and its key (e.g. `SCRUM-24`) appears in GitHub so Jira can show the branches, commits and pull requests in the work item's **Development** section.

| What | Rule | Example |
|---|---|---|
| Branch | `SCRUM-<n>-short-description`, lowercase, hyphens | `SCRUM-24-vat-check` |
| Commit message | Starts with the key, then what changed in the imperative | `SCRUM-24 Add VIES client with 8 s timeout` |
| Pull request title | Starts with the key | `SCRUM-24 Check VAT number and company name via the API` |

Work without a Jira key does not get merged. If something has no work item yet, create one first.

### Branches and pull requests
- One work item = one branch = one pull request.
- Nobody pushes directly to `main`. Every change goes through a pull request.
- A pull request needs **one approving review from another team member** and **green CI** (ruff + pytest) before it is merged.
- Keep pull requests small; a reviewer should be able to read one in under 30 minutes.
- In the pull request description, list the acceptance criteria from the Jira work item and tick off which ones are met.
- The author merges after approval and moves the Jira work item to Done only when the Definition of Done is met.

### Definition of Done
A work item is done when:
- [ ] All acceptance criteria in the Jira work item are met and can be shown in a demo
- [ ] Code is reviewed and approved by another team member
- [ ] CI is green: ruff passes and all tests pass
- [ ] New logic has tests; test coverage of the check logic stays at or above 70 %
- [ ] Every new test names the SRS requirement ID(s) it verifies in its docstring (see [Test names and SRS requirement IDs](#test-names-and-srs-requirement-ids))
- [ ] Every database query is scoped to the user's organization, with a test that a user of organization A gets 404 on organization B's data (REQ-FUNC-013)
- [ ] No secrets, API keys or personal data are committed
- [ ] Documentation (this README, AGENTS.md, API reference) is updated if behaviour or setup changed
- [ ] If a table was added or changed, the ER diagram is regenerated (`python manage.py er_diagram --write`, see [Data model](#data-model))
- [ ] The Jira work item links to the merged pull request (via its key) and is moved to Done

### Secrets
Credentials (database URL, email account, data-source access) live only in environment variables and the host's secret settings. Never commit `.env` files or keys; if one is committed by mistake, tell the team immediately so it can be revoked.

## Working with AI coding agents

Team members may use AI coding agents (Claude Code, Codex, Copilot and others) to write code. So that every agent produces code in the same style and follows the same rules, the project's shared instructions live in **[AGENTS.md](AGENTS.md)** at the root of this repository.

- **Every agent must read AGENTS.md.** Most agents load it automatically. Claude Code reads `CLAUDE.md`, which in this repository only points to AGENTS.md, so there is one source of truth.
- **Change the rules in AGENTS.md, not in your own prompts.** If you find a convention missing, add it to AGENTS.md in a pull request so every teammate's agent picks it up.
- **You are responsible for what you merge.** Read and understand agent-written code before opening the pull request; you must be able to explain it in a review or at the sprint review.
- **Reviews stay human.** An agent may help review, but the approving review comes from a team member.
- **Security-sensitive code** (login, API tokens, tenant isolation, deletion) gets an especially careful human review.
- **Never give an agent secrets** such as passwords, tokens or the `.env` file contents.
