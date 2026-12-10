"""The audit log page of an organization (REQ-FUNC-062, UC-08, SCRUM-34).

Only Org Admins see it (SRS Appendix A, REQ-SEC-007), and only their own organization's entries (REQ-FUNC-013).
"""

from datetime import date, timedelta

from django import forms
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.http import HttpResponseForbidden
from django.shortcuts import render
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from checks.listing import start_of_day_utc

from .log import describe
from .models import AuditEntry

PAGE_SIZE = 50


class AuditFilterForm(forms.Form):
    """Filters read from the query string; all optional."""

    date_from = forms.DateField(
        label=gettext_lazy("From (UTC)"), required=False, widget=forms.DateInput(attrs={"type": "date"})
    )
    date_to = forms.DateField(
        label=gettext_lazy("To (UTC)"), required=False, widget=forms.DateInput(attrs={"type": "date"})
    )
    action = forms.ChoiceField(
        label=gettext_lazy("Action"),
        required=False,
        choices=[("", gettext_lazy("Any action")), *AuditEntry.Action.choices],
    )
    user = forms.CharField(label=gettext_lazy("User"), required=False, max_length=254)
    text = forms.CharField(
        label=gettext_lazy("Concerns"),
        required=False,
        max_length=300,
        help_text=gettext_lazy("Part of a member's email or a token's name"),
    )

    def clean(self):
        cleaned = super().clean()
        date_from, date_to = cleaned.get("date_from"), cleaned.get("date_to")
        if date_from and date_to and date_from > date_to:
            self.add_error("date_to", _("The end date must not be before the start date."))
        return cleaned


def can_view_audit_log(user):
    """Org Admins of an organization; the Super Admin has none (SRS Appendix A)."""
    return user.is_authenticated and user.is_org_admin and user.organization_id is not None


def filter_entries(queryset, filters):
    """Date range by created_at (UTC days, both inclusive), action, acting user and target (contains)."""
    if filters.get("date_from"):
        queryset = queryset.filter(created_at__gte=start_of_day_utc(filters["date_from"]))
    if filters.get("date_to") and filters["date_to"] < date.max:
        queryset = queryset.filter(created_at__lt=start_of_day_utc(filters["date_to"] + timedelta(days=1)))
    if filters.get("action"):
        queryset = queryset.filter(action=filters["action"])
    if filters.get("user"):
        queryset = queryset.filter(actor_email__icontains=filters["user"].strip())
    if filters.get("text"):
        queryset = queryset.filter(target__icontains=filters["text"].strip())
    return queryset


@login_required
def audit_log(request):
    """GET /audit/: the organization's audit entries, newest first, 50 per page."""
    if not can_view_audit_log(request.user):
        return HttpResponseForbidden(_("Only Organization Admins can see the audit log."))

    entries = AuditEntry.objects.filter(organization_id=request.user.organization_id)
    form = AuditFilterForm(request.GET)
    page = None
    if form.is_valid():
        page = Paginator(filter_entries(entries, form.cleaned_data), PAGE_SIZE).get_page(request.GET.get("page"))
        for entry in page:
            entry.description = describe(entry)
    return render(request, "audit/audit_log.html", {"form": form, "page": page})
