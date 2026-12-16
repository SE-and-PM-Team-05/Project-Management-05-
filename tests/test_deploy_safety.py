"""Zero-downtime deploys, rollback and daily backups (REQ-AVAIL-002, REQ-AVAIL-003).

Render runs `migrate` in build.sh while the previous version still serves traffic, and a rollback runs the previous
version against the new schema (Render does not roll back the database). So a migration must keep working with the
code of the version before it: add things, never remove or rename in the same release ("expand/contract",
docs/operations.md).
"""

import re
from pathlib import Path

from django.db import migrations
from django.db.migrations.loader import MigrationLoader
from django.db.models.fields import NOT_PROVIDED

BASE_DIR = Path(__file__).resolve().parent.parent
OWN_APPS = ("accounts", "checks", "audit")
BACKUP_WORKFLOW = BASE_DIR / ".github" / "workflows" / "backup-db.yml"

# Migrations that break the previous version's code. Each one was deployed before this rule existed, or is a
# "contract" step that ships only after a release that no longer uses what it removes; add new ones only like that,
# with the reason in the pull request.
ALLOWED_BREAKING = {
    ("accounts", "0002_organization"),
    ("accounts", "0006_api_token_rate_limit"),
    ("accounts", "0009_check_rate_limit_per_user"),
    ("accounts", "0010_organization_is_active"),
}

REMOVING = (
    migrations.RemoveField,
    migrations.DeleteModel,
    migrations.RenameField,
    migrations.RenameModel,
    migrations.AlterModelTable,
)


def breaks_previous_code(operation, state_before, app_label):
    """True if code written for the schema before this operation can fail against the schema after it."""
    if isinstance(operation, REMOVING):
        return True
    field = getattr(operation, "field", None)
    if isinstance(operation, migrations.AddField):
        # Old code inserts rows without the new column: it needs NULL or a default in the database itself.
        return not (field.null or field.many_to_many or field.db_default is not NOT_PROVIDED)
    if isinstance(operation, migrations.AlterField):
        old_field = state_before.models[app_label, operation.model_name_lower].fields[operation.name]
        return old_field.null and not field.null
    return False


def breaking_migrations():
    loader = MigrationLoader(None, ignore_no_migrations=True)
    found = set()
    for (app_label, name), migration in loader.disk_migrations.items():
        if app_label not in OWN_APPS:
            continue
        state = loader.project_state((app_label, name), at_end=False)
        for operation in migration.operations:
            if breaks_previous_code(operation, state, app_label):
                found.add((app_label, name))
            operation.state_forwards(app_label, state)
    return found


def test_migrations_keep_the_previous_version_working():
    """REQ-AVAIL-002: no migration removes, renames or tightens what the previous version's code still uses."""
    assert breaking_migrations() - ALLOWED_BREAKING == set()


def test_breaking_operations_are_recognised():
    # Shows that the test above would notice a breaking migration.
    """REQ-AVAIL-002."""
    from django.db import models

    state = MigrationLoader(None).project_state()
    assert breaks_previous_code(migrations.RemoveField("organization", "address"), state, "accounts")
    assert breaks_previous_code(
        migrations.AddField("organization", "x", models.BooleanField(default=False)), state, "accounts"
    )
    assert not breaks_previous_code(
        migrations.AddField("organization", "x", models.BooleanField(db_default=False)), state, "accounts"
    )
    assert not breaks_previous_code(
        migrations.AddField("organization", "x", models.TextField(null=True)), state, "accounts"
    )


def test_deploys_migrate_before_the_new_version_gets_traffic():
    """REQ-AVAIL-002: build.sh migrates; Render switches traffic only after /healthz answers (README, Deployment)."""
    build = (BASE_DIR / "build.sh").read_text()
    assert "python manage.py migrate --no-input" in build
    assert "| Health Check Path | `/healthz` |" in (BASE_DIR / "README.md").read_text(encoding="utf-8")


def test_backup_runs_daily_and_keeps_backups_at_most_7_days():
    """REQ-AVAIL-003, REQ-COMP-002: one backup a day, deleted before it is 7 days old plus one daily run."""
    workflow = BACKUP_WORKFLOW.read_text()
    assert re.search(r'cron: "\d+ \d+ \* \* \*"', workflow)
    max_age = int(re.search(r'MAX_AGE_HOURS: "(\d+)"', workflow).group(1))
    # Deleted at the first run after this age, so a backup lives at most MAX_AGE_HOURS + ~24 h.
    assert 6 * 24 <= max_age <= 7 * 24 - 12


def test_backup_deletes_old_backups_only_after_making_a_new_one():
    """REQ-AVAIL-003: if Neon refuses new backups, the job must not delete the old ones day by day."""
    workflow = BACKUP_WORKFLOW.read_text()
    create, delete = workflow.index("-X POST"), workflow.index("-X DELETE")
    assert create < delete
    # A failed create leaves the step before anything is deleted.
    assert "exit 1" in workflow[create:delete]


def test_backup_never_moves_data_out_of_neon():
    """REQ-AVAIL-003, REQ-COMP-005: the job only calls Neon's API; it has no database connection string."""
    workflow = BACKUP_WORKFLOW.read_text()
    assert "DATABASE_URL" not in workflow
    assert "pg_dump" not in workflow
    assert set(re.findall(r"\$\{\{\s*(?:secrets|vars)\.(\w+)", workflow)) == {"NEON_API_KEY", "NEON_PROJECT_ID"}
    assert re.search(r"^permissions:\s*\n\s+contents: read\s*$", workflow, re.MULTILINE)
