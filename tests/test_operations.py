"""Daily encrypted backups with a test restore, and deploys without downtime (REQ-AVAIL-002, REQ-AVAIL-003,
docs/operations.md)."""

import re
from pathlib import Path
from unittest import mock

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from loadtest.availability import evaluate_availability
from loadtest.run import Sample
from tests.test_sync_workflow import SECRET_PLACEHOLDER, load_settings

ROOT = Path(__file__).resolve().parent.parent
BACKUP = (ROOT / ".github" / "workflows" / "backup.yml").read_text(encoding="utf-8")


def test_backup_runs_daily():
    """REQ-AVAIL-003: a scheduled run every day, and by hand for the first test restore."""
    assert re.search(r'cron: "\d+ \d+ \* \* \*"', BACKUP)
    assert "workflow_dispatch:" in BACKUP


def test_backup_is_encrypted_before_it_is_uploaded_and_kept_7_days():
    """REQ-AVAIL-003, REQ-COMP-002: the repository is public, so only the encrypted file leaves the runner; GitHub
    deletes it after 7 days, so deleted data leaves the backups after the 7-day window."""
    encrypt = BACKUP.index("--symmetric --cipher-algo AES256")
    upload = BACKUP.index("actions/upload-artifact")
    assert encrypt < upload
    upload_step = BACKUP[upload : BACKUP.index("restore-test:")]
    assert "path: backup.dump.gpg" in upload_step
    assert "retention-days: 7" in upload_step
    assert "rm backup.dump" in BACKUP[encrypt:upload]


def test_every_backup_is_test_restored():
    """REQ-AVAIL-003: the second job restores the backup into an empty database and checks it with the app."""
    restore = BACKUP[BACKUP.index("restore-test:") :]
    assert "needs: backup" in restore
    assert "pg_restore" in restore
    assert "python manage.py verify_restore" in restore


def test_the_restore_job_can_load_the_settings():
    """REQ-AVAIL-003: like the sync job, the restore job runs with debug off and only its own variables."""
    restore = BACKUP[BACKUP.index("restore-test:") :]
    env = {
        key: SECRET_PLACEHOLDER if value.startswith("${{") else value.strip("\"'")
        for key, value in re.findall(r"^\s+([A-Z][A-Z0-9_]*):\s*(\S.*?)\s*$", restore, re.MULTILINE)
    }
    assert load_settings(env).returncode == 0


@pytest.mark.django_db
def test_verify_restore_passes_on_a_complete_database(capsys):
    """REQ-AVAIL-003: every migration applied; prints row counts, no row contents."""
    call_command("verify_restore")
    out = capsys.readouterr().out
    assert "checks.CheckRequest: 0 rows" in out
    assert "Restore verified" in out


@pytest.mark.django_db
def test_verify_restore_fails_when_migrations_are_missing():
    """REQ-AVAIL-003: an empty or half-restored database lacks migrations and must fail the job."""
    missing = [(mock.Mock(app_label="checks", name="0006"), False)]
    missing[0][0].name = "0006_check_request_received_at_index"
    with mock.patch("django.db.migrations.executor.MigrationExecutor.migration_plan", return_value=missing):
        with pytest.raises(CommandError, match="lacks 1 migration"):
            call_command("verify_restore")


@pytest.mark.django_db
def test_health_check_for_deploys_does_not_touch_the_database(client, django_assert_num_queries):
    """REQ-AVAIL-002: Render switches to a new version only after /healthz answers; it must answer even while the
    database is busy, and without waking Neon."""
    with django_assert_num_queries(0):
        response = client.get("/healthz")
    assert response.status_code == 200


def probes(statuses):
    return [Sample(i, i * 0.5, i * 0.5, 0.05, status) for i, status in enumerate(statuses)]


def test_a_deploy_without_downtime_answers_every_probe():
    """REQ-AVAIL-002: the availability probe passes only if every request during the deploy answered 200."""
    assert evaluate_availability(probes([200] * 1200))[0]
    passed, _, reasons = evaluate_availability(probes([200] * 1198 + [502, None]))
    assert not passed
    assert reasons == ["2 of 1200 requests did not answer 200 (see statuses)"]
