from django.core.management.base import BaseCommand, CommandError

from checks.models import SyncLog
from checks.sync import sync_listed_people
from monitoring.logs import log_context, new_request_id


class Command(BaseCommand):
    help = (
        "Read the people of the companies on the BMF list from the Firmenbuch and log the run "
        "(REQ-FUNC-080, REQ-FUNC-072). Run it after sync_bmf."
    )

    def handle(self, *args, **options):
        # One ID for all log lines of this run, like a request ID (REQ-OBS-001).
        with log_context(request_id=f"sync-{new_request_id()}"):
            log = sync_listed_people()
        if log.outcome != SyncLog.OUTCOME_SUCCESS:
            # A non-zero exit turns the GitHub Actions run red, which notifies the team.
            raise CommandError(
                f"Sync of the listed companies' people failed: {log.error_message}. The last good copy was kept."
            )
        message = f"Sync of the listed companies' people succeeded: {log.number_of_entries} people."
        if log.error_message:
            message += f" {log.error_message}."
        self.stdout.write(message)
