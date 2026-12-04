# Operations: backups, restore, deploys, rollback

Runbook and verification records for **REQ-AVAIL-003** (daily backups, restorable within 7 days) and **REQ-AVAIL-002** (deploys without downtime, rollback within 5 minutes). Logs, health and alerts: [observability.md](observability.md).

## Backups (REQ-AVAIL-003)

Two layers:

| Layer | What | Window | Plan |
|---|---|---|---|
| **Neon instant restore** | Neon keeps every change and can return the database to any moment in its history window, in seconds | Free: **6 hours** (the maximum). Launch: up to 7 days | built in |
| **Daily dump** (`.github/workflows/backup.yml`) | `pg_dump` of the whole database at 02:47 UTC, encrypted with AES-256 (`gpg`), kept by GitHub for **7 days** | 7 daily copies | free |

On the Free plan only the daily dump reaches back 7 days, so it is what meets REQ-AVAIL-003. On the Launch plan, set Neon → Settings → Instant restore → history window to 7 days; then both layers meet it. Neon's layer reaches every minute, not only 02:47, and stays in the EU (docs/compliance.md). That costs history storage at $0.20 per GB-month and needs the customer's approval (REQ-COST-001).

**Every backup is test-restored.** The workflow's second job downloads the backup it just made, decrypts it, restores it into an empty PostgreSQL 18 and runs `python manage.py verify_restore`. That command fails if any migration is missing, which also catches an empty or half-restored database, and prints the row count of every table, no row contents. A red run means the backup can't be trusted. GitHub then emails whoever last changed the workflow's `cron` line, so watch the Actions tab too.

After 7 days GitHub deletes a backup (`retention-days: 7`), so data deleted in the app is gone from all backups 7 days later (REQ-COMP-002). The organization's maximum artifact retention (30 days, set for REQ-OBS-001) is higher, so the 7 days apply.

### Setup (once)

1. **Passphrase:** create one with `python -c "import secrets; print(secrets.token_urlsafe(32))"`. Store it in the team's password manager: **without it no backup can be restored, and GitHub can't show it again.**
2. **Repository secrets** (Settings → Secrets and variables → Actions):
   - `BACKUP_PASSPHRASE`: the passphrase
   - `BACKUP_DATABASE_URL`: Neon's **direct** connection string, the one without `-pooler` in the host. `pg_dump` works best without the pooler.
3. **First run:** Actions → **Daily backup** → Run workflow. Both jobs must turn green, and the restore job's log lists the row counts. That run is the test restore of REQ-AVAIL-003. Note its date and link in the sprint review notes.

### Restoring production

**A mistake in the last few hours** (rows deleted by accident, a bad migration): use Neon. Neon → the project → Restore → pick the moment before the mistake. First restore into a new branch and check it, then restore the production branch, which Neon does in place. This is the fastest way and loses only what happened after that moment.

**Anything older, or Neon itself lost:** use a daily dump.

1. Actions → **Daily backup** → the run of the day you need → Artifacts → `database-backup` → download and unzip `backup.dump.gpg`.
2. Decrypt it: `gpg --decrypt --output backup.dump backup.dump.gpg` (asks for the passphrase).
3. Restore into a **new** Neon branch or database, never straight over production:
   `pg_restore --no-owner --no-privileges --dbname "<connection string of the new branch>" backup.dump`
4. Check it: `DATABASE_URL=<new branch> python manage.py verify_restore`.
5. Point Render's `DATABASE_URL` at the restored branch and deploy, or copy the rows you need back. Delete `backup.dump` from your machine afterwards: it holds customer data.

Everything since 02:47 that day is lost with this path; mention it to the customer.

## Deploys without downtime (REQ-AVAIL-002)

A push to `main` deploys after green CI (README, Deployment). Render builds the new version and starts it next to the running one. It sends traffic to the new instance only after it answers the health check (`/healthz`). If it never does, Render discards it and the old version keeps serving. After the switch, the old instance keeps running for 60 seconds, then gets SIGTERM. gunicorn lets running requests finish for up to 30 seconds (`graceful_timeout`, `gunicorn.conf.py`), and a check ends within about 8 seconds.

**The one rule this depends on: migrations must not break the running version.** `build.sh` runs `migrate` during the build, while the old version is still serving with the new schema. So every migration must be one the old code can live with:

| Safe in one deploy | Needs two deploys (expand, then contract) |
|---|---|
| new table, new nullable column or column with a default, new index | renaming or deleting a column or table: first deploy code that no longer uses it, then remove it in a later deploy |
| | making a column NOT NULL: first fill it and write it everywhere, then add the constraint |

Reviewers check this for every pull request that adds a migration. The same rule makes rollback safe: a rollback brings back the old code, not the old schema.

### Showing it (demonstration)

1. On your machine: `python -m loadtest.availability --url https://<your-service>.onrender.com --duration 600`. It asks `/healthz` twice a second and fails on any answer other than 200.
2. Render → the service → Manual Deploy → Deploy latest commit (or merge a pull request).
3. When the deploy shows **Live** and a minute has passed, stop waiting; the tool ends after 10 minutes with `PASSED` or `FAILED`.

On the free instance, the service must be awake before starting (the uptime monitor keeps it awake; docs/observability.md).

## Rollback within 5 minutes (REQ-AVAIL-002)

Render → the service → **Deploys** → a recent successful deploy → **Rollback** → *Rollback to this deploy*. Render reuses that deploy's build, so nothing is built again, and it goes live through the same health check without downtime. On the free instance type only the **two most recent previous deploys** can be rolled back to; for anything older, deploy that commit with Manual Deploy → *Deploy a specific commit*, which builds again and takes longer.

A rollback does not touch the database. Thanks to the migration rule above, the previous code still works with the current schema. If a migration itself was the mistake, restore the database (above) as well.

The CI `deploy` job deploys every green push to `main`, so after a rollback, revert the bad commit on `main` in a pull request. Otherwise the next merge deploys it again.

### Showing it (demonstration)

Start `python -m loadtest.availability …` as above, click Rollback, and time it from the click until the Deploys page shows the old deploy as **Live**. It must be under 5 minutes, and the tool must report `PASSED`. Record both in the table below.

## Records

| Date | What | Result | Time | By |
|---|---|---|---|---|
| | first backup run with test restore | | | |
| | deploy during `loadtest.availability` | | | |
| | rollback during `loadtest.availability` | | | |
