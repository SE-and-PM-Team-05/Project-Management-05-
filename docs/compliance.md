# Compliance: data inventory, hosting, emails

Verification records for **REQ-COMP-001** (personal data and notices), **REQ-COMP-005** (EU hosting) and **REQ-COMP-006** (transactional emails), all verified by inspection. The privacy notice (`/privacy/`, `templates/legal/privacy.html`) is written from this page: change both in the same pull request. The legal wording of the privacy notice, the Impressum and the terms is reviewed by the customer (SRS OD-09).

## Notices on every page (REQ-COMP-001)

| Pages | How the links get there | Verified by |
|---|---|---|
| Every page of the app | footer of `templates/base.html`: Terms of use · Privacy notice · Impressum | `tests/test_legal_pages.py` (every template extends `base.html`; pages for each role and the public pages) |
| Admin site (`/admin/`) | footer of `templates/admin/base_site.html` | `tests/test_legal_pages.py` (admin login page) |
| Keycloak (login, registration, password reset) | **not yet**: Keycloak shows its own pages | open, see below |

Both pages are public, so they can be read before registering. The operator's name, address and contact email come from `OPERATOR_NAME`, `OPERATOR_ADDRESS` and `CONTACT_EMAIL` (README, Environment variables). `manage.py check --deploy` warns if `CONTACT_EMAIL` is empty, and CI runs that check.

**Open: Keycloak pages.** Users type their email address and password on Keycloak's login and registration pages, which are served by the Keycloak service and don't use our templates. To put the two links there as well, the realm needs a small custom login theme: a `login` theme that extends `keycloak.v2` and adds the links to `template.ftl`, built into `keycloak/Dockerfile`. This is a separate ticket (Keycloak theme), because it changes the Keycloak image and must be tested on the Keycloak service. Until then, the app's home page, which every user sees before clicking Login or Register, carries both links.

## Data inventory (REQ-COMP-001)

Every field of every model, what it holds, why it is needed and how long it is kept. `tests/test_compliance.py` fails if a model field is missing here, so a new field can't be added without deciding whether it is needed. **Personal** marks personal data under the GDPR.

### accounts

| Field | Personal | Purpose | Kept until |
|---|---|---|---|
| `Organization.id`, `Organization.created_at` | – | identity of the customer organization | organization deleted |
| `Organization.name`, `Organization.address`, `Organization.vat_number` | – (a company; personal only for a sole trader) | shown on evidence; VAT number sent to VIES and HFU as the requester (REQ-FUNC-004) | organization deleted |
| `Organization.is_verified`, `Organization.vat_verified_at` | – | registration state (REQ-FUNC-004) | organization deleted |
| `Organization.terms_accepted_at` | – | proof that the terms were accepted (REQ-COMP-003) | organization deleted |
| `User.id`, `User.email` | yes | login and contact; matched with the Keycloak account | user deleted |
| `User.first_name`, `User.last_name` | yes | shown as the requester of a check and in the team list | user deleted |
| `User.organization`, `User.is_org_admin`, `User.is_request_user`, `User.is_review_user` | yes (linked to the user) | tenant and roles (REQ-FUNC-012) | user deleted |
| `User.is_active`, `User.is_staff`, `User.is_superuser`, `User.must_change_password` | yes (linked to the user) | deactivation (REQ-FUNC-023), Super Admin (REQ-FUNC-005) | user deleted |
| `User.password` | yes | Super Admin only: salted PBKDF2 hash; empty and unusable for everyone else, whose password Keycloak keeps (REQ-SEC-002) | user deleted |
| `User.last_login`, `User.date_joined` | yes | set by Django; shown to the Super Admin | user deleted |
| `User.groups`, `User.user_permissions` | yes (linked to the user) | Django's permission tables; not used, always empty | user deleted |
| `User.check_window_started_at`, `User.check_window_count` | yes (linked to the user) | rate limit (REQ-SEC-003) | overwritten every minute; user deleted |
| `LoginFailure.id`, `LoginFailure.email`, `LoginFailure.count`, `LoginFailure.last_failed_at` | yes (email) | admin login lockout (REQ-SEC-004) | cleared by the next successful login; a stale row is harmless and holds only the address typed |
| `Invitation.id`, `Invitation.organization`, `Invitation.email` | yes (email) | invitation to join (REQ-FUNC-004) | organization deleted |
| `Invitation.token_hash` | – | SHA-256 of the link's token; the token itself is never stored | organization deleted |
| `Invitation.is_org_admin`, `Invitation.is_request_user`, `Invitation.is_review_user` | – | roles given on acceptance | organization deleted |
| `Invitation.created_at`, `Invitation.expires_at`, `Invitation.accepted_at`, `Invitation.revoked_at` | – | 7-day validity | organization deleted |
| `ApiToken.id`, `ApiToken.user`, `ApiToken.name`, `ApiToken.prefix`, `ApiToken.created_by` | yes (linked to a user) | token management (REQ-FUNC-020…022) | user deleted |
| `ApiToken.token_hash` | – | SHA-256 of the token; the token itself is never stored (REQ-SEC-002) | user deleted |
| `ApiToken.created_at`, `ApiToken.last_used_at`, `ApiToken.expires_at`, `ApiToken.revoked_at` | yes (linked to a user) | token management | user deleted |

### checks

| Field | Personal | Purpose | Kept until |
|---|---|---|---|
| `CheckRequest.id`, `CheckRequest.organization`, `CheckRequest.channel`, `CheckRequest.token_name` | – | evidence: which organization, how (REQ-FUNC-050) | the organization deletes the request (REQ-FUNC-060) or itself |
| `CheckRequest.requested_by`, `CheckRequest.requested_by_name` | yes | evidence: who checked; the name stays when the user is deleted (REQ-COMP-002) | request deleted |
| `CheckRequest.vat_number`, `CheckRequest.company_name`, `CheckRequest.company_register_number`, `CheckRequest.address`, `CheckRequest.required_license_codes`, `CheckRequest.reference` | – (a company; personal for a sole trader) | the partner as entered (REQ-FUNC-050) | request deleted |
| `CheckRequest.received_at`, `CheckRequest.completed_at`, `CheckRequest.all_checks_passed` | – | evidence | request deleted |
| `CheckRequestResult.id`, `CheckRequestResult.request`, `CheckRequestResult.position`, `CheckRequestResult.check_name`, `CheckRequestResult.result`, `CheckRequestResult.reason`, `CheckRequestResult.source`, `CheckRequestResult.data_timestamp`, `CheckRequestResult.stale` | – | evidence: each check's answer (REQ-FUNC-045) | request deleted |
| `CheckRequestResult.details` | sometimes: GISA returns the person responsible for a trade license | evidence of what the source answered (docs/sources/register-result-details.md) | request deleted |
| `FakeCompany.id`, `FakeCompany.name`, `FakeCompany.vat_number`, `FakeCompany.company_register_number`, `FakeCompany.address`, `FakeCompany.date_listed` | – (companies; dates of birth from the feed are left out) | BMF list of sham companies (REQ-FUNC-033) | replaced by every daily sync |
| `SyncLog.id`, `SyncLog.source`, `SyncLog.start_time`, `SyncLog.end_time`, `SyncLog.outcome`, `SyncLog.number_of_entries`, `SyncLog.feed_timestamp`, `SyncLog.error_message` | – | sync log (REQ-FUNC-072) | kept; no personal data |

### monitoring

| Field | Personal | Purpose | Kept until |
|---|---|---|---|
| `Alert.id`, `Alert.kind`, `Alert.window_start`, `Alert.sent_at`, `Alert.subject`, `Alert.body` | – (counts, times, request IDs) | alerts sent to the team (REQ-OBS-003) | kept; no personal data |

### Outside the app's tables

| Where | What | Kept |
|---|---|---|
| `django_session` | session ID, user ID, CSRF data | 8 h without activity (REQ-SEC-006); expired rows are deleted daily by `clearsessions` in the sync job (`.github/workflows/sync-bmf.yml`) |
| Keycloak database | email, name, password hash; brute-force counters per account | until the account is deleted in Keycloak |
| Logs (Render, GitHub Actions) | app: request IDs, organization IDs, URL patterns; no names, emails, IPs or secrets (docs/observability.md). Keycloak: failed logins with email and IP address | at most 30 days (Render: 7) |
| Backups (GitHub Actions artifact) | the whole database, encrypted | 7 days (docs/operations.md) |

## Hosting in the EU (REQ-COMP-005)

| Service | Provider | Region | Personal data |
|---|---|---|---|
| App | Render | Frankfurt (EU Central), set when the service was created | yes, in transit |
| Keycloak | Render | Frankfurt | yes |
| Database (app and Keycloak) | Neon | EU region (AWS Europe Central, Frankfurt, as in the README) | yes |
| Email | Brevo (Sendinblue SAS, France) | EU | email addresses, names |
| Backups | GitHub | USA | yes, **encrypted** before upload; only the team has the key |
| CI, sync and backup jobs | GitHub Actions | USA | the jobs connect to the database; logs hold no personal data |
| Uptime monitor | UptimeRobot | – | none: it only calls `/healthz` |

**How to inspect:** Render → each service → Settings → Region; Neon → the project → Settings → Region; Brevo → account data location. Record the result in the sprint review notes.

Everything with personal data at rest runs in the EU except the encrypted backups and the job runners on GitHub. REQ-COMP-005 is a *should*. The alternative that keeps backups in the EU is Neon's own history on the Launch plan (7 days, docs/operations.md); with it, the GitHub backup can be switched off. This is a decision for the customer, because the Launch plan costs money (REQ-COST-001). Render and Neon are US companies operating EU regions; their data processing agreements are part of their terms and should be filed with the team's documents.

## Emails are transactional only (REQ-COMP-006)

| Email | Sent by | To | Trigger |
|---|---|---|---|
| Invitation to an organization | the app, `accounts/views.py` `invite_member` | the invited address | an Org Admin invites someone |
| Email verification | Keycloak | the user | registration |
| Password reset | Keycloak | the user | the user asks for it |
| Alert | the app, `monitoring/alerts.py` | the team only (`ALERT_EMAILS`) | failed syncs, 5xx answers (REQ-OBS-003) |

There is no newsletter, marketing or reminder email, and no list of subscribers. `tests/test_compliance.py` fails if code anywhere else starts sending email, so a new email needs a decision and an entry here. In Keycloak, only the email-based flows above are switched on (`keycloak/bizpartnercheck-realm.json`). In Brevo, only the SMTP relay is used, not its marketing features.
