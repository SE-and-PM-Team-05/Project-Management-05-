# Operations: backups, restore, deploys and rollback

How BizPartnerCheck stays recoverable (REQ-AVAIL-002, REQ-AVAIL-003) and where its data lives (REQ-COMP-005). The one-time setup of the services is in the README, section [Deployment](../README.md#deployment).

## Where everything runs (REQ-COMP-005)

| What | Provider | Region |
|---|---|---|
| App (Django) | Render web service | Frankfurt (EU Central) |
| Login (Keycloak) | Render web service | Frankfurt (EU Central) |
| Databases `neondb` (app) and `keycloak` | Neon, one project, branch `production` | AWS Europe Central (Frankfurt) |
| Backups | Neon branches in the same project | same as the database |
| Email | Brevo SMTP | EU |

GitHub Actions (CI, the daily BMF sync and the daily backup) runs outside the EU. None of these jobs reads personal data: CI uses its own throw-away database, the sync only writes the public BMF list, and the backup job only sends Neon API calls. Keep it that way: never `pg_dump` the production database in a workflow or store a dump as a GitHub artifact.

## Backups (REQ-AVAIL-003)

`.github/workflows/backup-db.yml` runs every day at 02:41 UTC. It asks Neon to create a branch named `backup-<date>-<time>` from `production`. A Neon branch is a copy-on-write snapshot of every database on the branch (the app's and Keycloak's), made in seconds, without a compute and without data leaving Neon. Only after today's backup exists does the job delete backups older than 156 hours (6.5 days), so each backup is deleted by the first run after that age and lives about 7 days. Deleted data is then gone from the backups too (REQ-COMP-002). If creating fails, the job deletes nothing and turns red, so the last good backups stay until someone fixes it.

Besides the daily branches, Neon's own instant restore can go back to any moment of the last 6 hours on the Free plan.

| Plan | Daily backups kept | Any point in time |
|---|---|---|
| Neon Free (current) | 7 (one per day, this workflow) | last 6 hours |
| Neon Launch | 7 (this workflow) | up to 7 days (set the history window to 7 days) |

REQ-AVAIL-003 asks for "any point within the last 7 days". On the Free plan, older points are only available to the day (the daily backups). Moving to the Launch plan closes that gap; this is a cost decision for the team and the customer.

### Setup (once)

1. Neon → Account settings → API keys → create a key named `github-backup`.
2. GitHub → Settings → Secrets and variables → Actions:
   - **Secret** `NEON_API_KEY`: the key from step 1.
   - **Variable** (tab *Variables*) `NEON_PROJECT_ID`: the project ID from Neon → Settings → General (e.g. `late-frost-12345678`).
3. Actions → **Daily database backup** → Run workflow. The run must be green and Neon → Branches must show a `backup-…` branch.

The Free plan allows 10 branches per project: `production`, up to 8 backups (for a moment during each run) and one restore-test branch. Don't keep other branches in the production project.

A failed run turns red in GitHub Actions, and GitHub emails whoever last changed the workflow's `cron` line. A run is also red if it could not delete an old backup: Neon refuses to delete a branch that has a child branch, so delete the restore-test branch first (see below).

## Restore

### Test restore (once per release, and after any change to the backup job)

Shows that a backup can be read back (acceptance criterion of REQ-AVAIL-003). It doesn't touch production.

1. Neon → Branches → pick a backup that is several days old → **Create child branch** named `restore-test`, with a compute.
2. Copy the `restore-test` connection string (Neon → Connect, branch `restore-test`, database `neondb`).
3. On your machine, in the repository with `.venv` active, for this terminal only:
   ```bash
   DATABASE_URL='<restore-test connection string>' python manage.py showmigrations --list | tail -5
   DATABASE_URL='<restore-test connection string>' python manage.py shell -c "from accounts.models import Organization; from checks.models import CheckRequest; print(Organization.objects.count(), CheckRequest.objects.count())"
   ```
   The migrations are applied and the counts match what production had on that day.
4. Delete the `restore-test` branch (Neon → Branches → `restore-test` → Delete). Otherwise the next backup run can't delete its parent backup and turns red.
5. Add a row to the log below.

| Date | Backup used | Checked by | Result |
|---|---|---|---|
| | | | |

### Restoring production after data loss

1. Stop writes if possible: run a manual backup first (Actions → Daily database backup → Run workflow), so the current state can be recovered too.
2. Within the last 6 hours: Neon → Branches → `production` → **Restore** → *From history*, pick the time just before the incident.
   Older: Neon → Branches → `production` → **Restore** → *From another branch*, pick the `backup-…` branch from before the incident.
   Neon keeps the replaced state as a branch named like `production_old_…`; delete it once the restore is confirmed (it counts towards the 10 branches).
3. The app and Keycloak reconnect by themselves (the settings check reused connections). Restart both Render services if pages fail.
4. Note the incident and the data lost between the backup and the incident in the sprint's notes.

## Deploys and rollback (REQ-AVAIL-002)

**Zero downtime.** A green build on `main` triggers Render's deploy hook (`.github/workflows/ci.yml`). Render builds the new version (`build.sh`, including `migrate`) while the old version keeps serving, starts the new instance, and moves traffic only after `/healthz` answers. If the new instance never becomes healthy, Render keeps the old one and marks the deploy failed. The old instance is stopped about a minute after the switch, and gunicorn finishes its running requests.

**Rollback within 5 minutes.** Render → the app service → Events (or Deploys) → the last good deploy → **Rollback**. Render reuses that deploy's build, so there is no new build and the switch takes about as long as a restart (well under 5 minutes). The free plan keeps the two previous deploys; for anything older, use Manual Deploy → *Deploy a specific commit* (a full build, a few minutes). After a rollback, revert the bad commit on `main` in a pull request, because the next green build deploys `main` again.

**Migrations must work with the previous version ("expand/contract").** Render runs `migrate` before the switch, so for a while the old code runs against the new schema; a rollback does not undo migrations either. Therefore, in one release:

- **Allowed:** new tables, new nullable columns, new columns with a database default (`db_default=`), new indexes, loosening a constraint.
- **Not allowed:** removing or renaming a column or table, making a column `NOT NULL`, adding a `NOT NULL` column without `db_default`. Do these in two releases: first ship code that no longer uses the old column (or fills the new one), then remove or tighten it in a later release.

`tests/test_deploy_safety.py` fails on a migration that breaks this rule. A planned "contract" step goes into its `ALLOWED_BREAKING` list in its own pull request, with the reason.

**Keycloak upgrades** migrate Keycloak's database on the first start and can't be rolled back by Render alone. Run a manual backup right before deploying a new Keycloak version; to go back, restore the `keycloak` database from that backup and deploy the previous image.

## Security review (REQ-SEC-008)

The OWASP Top 10 checklist with its findings is in [owasp-top10.md](owasp-top10.md). Repeat it before the final acceptance and whenever login, tokens, tenant isolation or hosting change.
