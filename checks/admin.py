from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import HttpResponseNotAllowed
from django.shortcuts import redirect
from django.urls import path

from .models import FakeCompany, ListedCompanyPerson, SyncLog
from .sync import sync_bmf

# There is on purpose no admin for CheckRequest and CheckRequestResult: the Super Admin never sees the content of
# an organization's check requests (REQ-FUNC-063). The organization screen shows only how many there are.


class ReadOnlyAdmin(admin.ModelAdmin):
    """View only: these rows are written by the sync job, never by hand (REQ-FUNC-072, REQ-REL-002)."""

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(FakeCompany)
class FakeCompanyAdmin(ReadOnlyAdmin):
    list_display = ["name", "vat_number", "company_register_number", "date_listed", "is_person"]
    search_fields = ["name", "vat_number", "company_register_number"]


@admin.register(ListedCompanyPerson)
class ListedCompanyPersonAdmin(ReadOnlyAdmin):
    """The people of the listed companies, from their Firmenbuch extracts (REQ-FUNC-080)."""

    list_display = ["name", "role", "company_register_number"]
    search_fields = ["name", "company_register_number"]


@admin.register(SyncLog)
class SyncLogAdmin(ReadOnlyAdmin):
    """The sync log, with a button to start a BMF sync now instead of waiting for the daily run (REQ-FUNC-074)."""

    list_display = ["source", "start_time", "end_time", "outcome", "number_of_entries", "feed_timestamp"]
    list_filter = ["source", "outcome"]
    change_list_template = "admin/checks/synclog/change_list.html"

    def get_urls(self):
        start = path("start-sync/", self.admin_site.admin_view(self.start_sync), name="checks_synclog_start_sync")
        return [start, *super().get_urls()]

    def start_sync(self, request):
        if request.method != "POST":
            return HttpResponseNotAllowed(["POST"])
        if not request.user.is_superuser:
            raise PermissionDenied
        # The same run as the daily job: it writes its own log row and never raises (checks/sync.py).
        log = sync_bmf()
        if log.outcome == SyncLog.OUTCOME_SUCCESS:
            self.message_user(request, f"BMF sync finished: {log.number_of_entries} entries.", messages.SUCCESS)
        else:
            self.message_user(request, f"BMF sync failed: {log.error_message}", messages.ERROR)
        return redirect("admin:checks_synclog_changelist")
