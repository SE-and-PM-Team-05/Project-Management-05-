"""Deleting stored check requests completely (REQ-FUNC-060, REQ-COMP-002, SCRUM-103).

Only Org Admins delete, and only their own organization's requests (SRS Appendix A, REQ-FUNC-013). A deletion
removes the requests and all their results from the database: no soft delete, no copy kept. What remains is one
audit entry per deletion with who, when, how many and the date range, never what the requests contained
(REQ-FUNC-061). Deleting is the only change a stored request allows; save(), update() and bulk_update() stay
blocked (REQ-FUNC-051, SCRUM-62).

The web pages delete a selection or every request in a date range, after a confirmation page; the API deletes one
request with DELETE /api/v1/checks/{id}, where the DELETE call itself is the confirmation.
"""

import uuid

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import Max, Min
from django.http import Http404, HttpResponseForbidden
from django.shortcuts import redirect, render
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy, ngettext
from django.views.decorators.http import require_POST

from audit import log

from .listing import filter_check_requests
from .models import CheckRequest

# The confirmation page lists the selected requests up to this number and only counts the rest.
CONFIRM_LIST_LIMIT = 50


def deletable_check_requests(user):
    """The requests `user` may delete, or None if they may delete none (SRS Appendix A: Org Admins only).

    Always the whole organization, never more (REQ-FUNC-013); the Super Admin has no organization and gets None.
    """
    if not (user.is_org_admin and user.organization_id):
        return None
    return CheckRequest.objects.filter(organization=user.organization)


class CountChanged(Exception):
    """The requests to delete are no longer as many as the confirmation page showed; nothing was deleted."""


def delete_check_requests(actor, requests, expected=None):
    """Delete `requests` (already scoped to the actor's organization) with all their results; return the count.

    With `expected`, the count the confirmation page showed, nothing is deleted and CountChanged is raised if the
    requests are now more or fewer, e.g. because a new check arrived in the date range in between (REQ-FUNC-060).
    Deleting and writing the audit entry happen in one transaction: either both or neither (REQ-FUNC-061). The
    entry gets the count and the first and last received_at, nothing else. Deleting nothing writes no entry.
    """
    with transaction.atomic():
        # Locks the rows, so the count and dates in the audit entry are exactly what is deleted. Only these IDs
        # are deleted below, so a request stored after this point is never deleted unseen.
        ids = list(requests.select_for_update().values_list("pk", flat=True))
        if expected is not None and len(ids) != expected:
            raise CountChanged
        if not ids:
            return 0
        selected = CheckRequest.objects.filter(pk__in=ids)
        dates = selected.aggregate(first=Min("received_at"), last=Max("received_at"))
        # CheckRequestResult rows go with their request (on_delete=CASCADE), in the same transaction.
        selected.delete()
        log.record_checks_deleted(actor, actor.organization, len(ids), dates["first"], dates["last"])
    return len(ids)


class DateRangeForm(forms.Form):
    """Delete every request received in a date range; UTC days, both inclusive, at least one of them given."""

    date_from = forms.DateField(
        label=gettext_lazy("From (UTC)"), required=False, widget=forms.DateInput(attrs={"type": "date"})
    )
    date_to = forms.DateField(
        label=gettext_lazy("To (UTC)"), required=False, widget=forms.DateInput(attrs={"type": "date"})
    )

    def clean(self):
        cleaned = super().clean()
        date_from, date_to = cleaned.get("date_from"), cleaned.get("date_to")
        if not self.errors and not (date_from or date_to):
            # No dates would mean every request of the organization; that needs a deliberate date.
            raise forms.ValidationError(_("Enter a start date, an end date or both."))
        if date_from and date_to and date_from > date_to:
            self.add_error("date_to", _("The end date must not be before the start date."))
        return cleaned


@login_required
@require_POST
def delete_checks(request):
    """POST /checks/delete: delete a selection (`ids`) or a date range (`date_from`, `date_to`) (REQ-FUNC-060).

    Without `confirm` the page shows what would be deleted and asks for confirmation; nothing is deleted. With
    `confirm` the same input is looked up again and deleted only if it still matches the shown count (`expected`);
    otherwise the confirmation page comes again with the new numbers. A selected ID that is not one of the
    organization's requests answers 404 and deletes nothing (REQ-FUNC-013).
    """
    user = request.user
    organization_requests = deletable_check_requests(user)
    if organization_requests is None:
        return HttpResponseForbidden(_("Only Org Admins can delete checks."))

    ids = request.POST.getlist("ids")
    date_form = None
    if ids:
        requests = selected_requests(organization_requests, ids)
    else:
        date_form = DateRangeForm(request.POST)
        if not date_form.is_valid():
            return render(request, "checks/delete_confirm.html", {"date_form": date_form}, status=400)
        requests = filter_check_requests(organization_requests, date_form.cleaned_data)

    changed = False
    if request.POST.get("confirm"):
        try:
            expected = int(request.POST.get("expected", ""))
        except ValueError:
            expected = -1  # never a count: show the confirmation page again
        try:
            count = delete_check_requests(user, requests, expected=expected)
        except CountChanged:
            # Something changed since the page was shown: show the new numbers and ask again, delete nothing.
            changed = True
        else:
            messages.success(
                request,
                ngettext("%(count)d check deleted.", "%(count)d checks deleted.", count) % {"count": count},
            )
            return redirect("check_list")

    count = requests.count()
    dates = requests.aggregate(first=Min("received_at"), last=Max("received_at"))
    context = {
        "ids": ids,
        "date_form": date_form,
        "count": count,
        "first": dates["first"],
        "last": dates["last"],
        "shown": requests.order_by("-received_at", "id")[:CONFIRM_LIST_LIMIT],
        "more": max(count - CONFIRM_LIST_LIMIT, 0),
        "changed": changed,
    }
    return render(request, "checks/delete_confirm.html", context)


def selected_requests(organization_requests, ids):
    """The organization's requests with these IDs; 404 if any ID is malformed or not one of them."""
    try:
        unique = {uuid.UUID(value) for value in ids}
    except ValueError as error:
        raise Http404 from error
    requests = organization_requests.filter(pk__in=unique)
    if requests.count() != len(unique):
        raise Http404
    return requests
