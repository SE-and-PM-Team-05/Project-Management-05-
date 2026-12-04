"""Check that a restored database is complete enough to run the app (REQ-AVAIL-003, docs/operations.md).

    python manage.py verify_restore

Run against a database restored from a backup (the restore job in .github/workflows/backup.yml does this every day).
Fails if any migration of the code is missing from the database, which also catches an empty or half-restored
database, and prints the number of rows per table, so the result can be compared with production. Prints no
content of any row.
"""

from django.apps import apps
from django.core.management.base import BaseCommand, CommandError
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

APPS = ("accounts", "checks", "monitoring")


class Command(BaseCommand):
    help = "Check that a restored database has every migration and print its row counts (REQ-AVAIL-003)."

    def handle(self, *args, **options):
        executor = MigrationExecutor(connection)
        missing = executor.migration_plan(executor.loader.graph.leaf_nodes())
        if missing:
            names = ", ".join(f"{migration.app_label}.{migration.name}" for migration, _ in missing)
            raise CommandError(f"The restored database lacks {len(missing)} migration(s): {names}")
        for label in APPS:
            for model in apps.get_app_config(label).get_models():
                self.stdout.write(f"{model._meta.label}: {model._base_manager.count()} rows")
        self.stdout.write(self.style.SUCCESS("Restore verified: every migration is applied."))
