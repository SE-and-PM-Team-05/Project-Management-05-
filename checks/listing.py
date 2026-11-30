"""The list of an organization's stored check requests, with filters, sorting and paging (REQ-FUNC-052, SCRUM-89).

The filtering lives in `filter_check_requests`, apart from the web view, so the report export (REQ-FUNC-053) and
the API list can reuse it. Every query starts from the requesting user's organization (REQ-FUNC-013).
"""

from datetime import UTC, datetime, time, timedelta

from django import forms
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Exists, OuterRef, Q
from django.http import HttpResponseForbidden
from django.shortcuts import render
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from accounts.validators import normalize_vat_number

from .models import CheckRequest, CheckRequestResult
from .results import FALSE, NOT_APPLICABLE, TRUE, UNKNOWN
from .sources import ADAPTERS

PAGE_SIZE = 50

# Sort keys offered in the list (value of ?sort=). A leading "-" sorts descending. Every ordering ends with
# the newest request first and the ID, so the order is stable from page to page.
SORT_FIELDS = {
    "received": "received_at",
    "vat": "vat_number",
    "name": "company_name",
    "user": "requested_by_name",
}
DEFAULT_SORT = "-received"
SORT_CHOICES = [(key, key) for field in SORT_FIELDS for key in (field, f"-{field}")]

RESULT_CHOICES = [("", gettext_lazy("Any result"))] + [
    (value, value) for value in (TRUE, FALSE, UNKNOWN, NOT_APPLICABLE)
]


def check_name_choices():
    """Every check the registered sources answer, in response order (REQ-MAINT-003)."""
    return [("", gettext_lazy("Any check"))] + [(name, name) for adapter in ADAPTERS for name in adapter.checks]


class CheckListFilterForm(forms.Form):
    """The filters of REQ-FUNC-052, read from the query string. All fields are optional."""

    date_from = forms.DateField(
        label=gettext_lazy("From (UTC)"), required=False, widget=forms.DateInput(attrs={"type": "date"})
    )
    date_to = forms.DateField(
        label=gettext_lazy("To (UTC)"), required=False, widget=forms.DateInput(attrs={"type": "date"})
    )
    vat_number = forms.CharField(label=gettext_lazy("VAT number"), required=False, max_length=30)
    company_name = forms.CharField(label=gettext_lazy("Company name"), required=False, max_length=200)
    requested_by = forms.CharField(label=gettext_lazy("Requested by"), required=False, max_length=300)
    check_name = forms.ChoiceField(label=gettext_lazy("Check"), required=False, choices=check_name_choices)
    result = forms.ChoiceField(label=gettext_lazy("Result"), required=False, choices=RESULT_CHOICES)
    sort = forms.ChoiceField(required=False, choices=SORT_CHOICES, widget=forms.HiddenInput)

    def clean_vat_number(self):
        # Same normalization as the check input (REQ-FUNC-030), so "atu 123" finds ATU12345678.
        return normalize_vat_number(self.cleaned_data["vat_number"])

    def clean(self):
        cleaned = super().clean()
        date_from, date_to = cleaned.get("date_from"), cleaned.get("date_to")
        if date_from and date_to and date_from > date_to:
            self.add_error("date_to", _("The end date must not be before the start date."))
        if cleaned.get("check_name") and not cleaned.get("result"):
            self.add_error("result", _("Choose the result to look for in this check."))
        return cleaned


def start_of_day_utc(day):
    return datetime.combine(day, time.min, tzinfo=UTC)


def filter_check_requests(queryset, filters):
    """Narrow `queryset` (already scoped to one organization) by the cleaned filters of CheckListFilterForm.

    - date range: by received_at; both dates are UTC days and inclusive
    - VAT number, company name, requesting user: case-insensitive "contains"; the user filter matches the stored
      name (kept even after the user is deleted) or the user's email address
    - result: requests with at least one check with this result, or with this result in the chosen check
    """
    if filters.get("date_from"):
        queryset = queryset.filter(received_at__gte=start_of_day_utc(filters["date_from"]))
    if filters.get("date_to"):
        queryset = queryset.filter(received_at__lt=start_of_day_utc(filters["date_to"] + timedelta(days=1)))
    if filters.get("vat_number"):
        queryset = queryset.filter(vat_number__icontains=filters["vat_number"])
    if filters.get("company_name"):
        queryset = queryset.filter(company_name__icontains=filters["company_name"].strip())
    if filters.get("requested_by"):
        user = filters["requested_by"].strip()
        queryset = queryset.filter(Q(requested_by_name__icontains=user) | Q(requested_by__email__icontains=user))
    if filters.get("result"):
        # EXISTS instead of a join, so a request with several matching checks is listed once.
        matching = CheckRequestResult.objects.filter(request=OuterRef("pk"), result=filters["result"])
        if filters.get("check_name"):
            matching = matching.filter(check_name=filters["check_name"])
        queryset = queryset.filter(Exists(matching))
    return queryset


def sort_check_requests(queryset, sort):
    """Order by one of SORT_CHOICES; unknown or empty keys fall back to newest first."""
    sort = sort or DEFAULT_SORT
    field = SORT_FIELDS.get(sort.lstrip("-"))
    if field is None:
        sort, field = DEFAULT_SORT, SORT_FIELDS[DEFAULT_SORT.lstrip("-")]
    ordering = [f"-{field}" if sort.startswith("-") else field]
    return queryset.order_by(*ordering, "-received_at", "id")


def can_view_organization_requests(user):
    """Review Users and Org Admins see all requests of their organization (SRS Appendix A, REQ-FUNC-052).

    The Super Admin has no organization and never sees request content (REQ-FUNC-063).
    """
    return bool(user.organization_id) and (user.is_review_user or user.is_org_admin)


@login_required
def check_list(request):
    """GET /checks/: the organization's check requests with filters, sorting and paging (REQ-FUNC-052)."""
    user = request.user
    if not can_view_organization_requests(user):
        return HttpResponseForbidden(_("Only Review Users and Org Admins can see the organization's checks."))

    form = CheckListFilterForm(request.GET)
    page = None
    sort = DEFAULT_SORT
    if form.is_valid():
        sort = form.cleaned_data["sort"] or DEFAULT_SORT
        queryset = CheckRequest.objects.filter(organization=user.organization)
        queryset = filter_check_requests(queryset, form.cleaned_data)
        queryset = sort_check_requests(queryset, sort).prefetch_related("results")
        page = Paginator(queryset, PAGE_SIZE).get_page(request.GET.get("page"))

    columns = [
        ("received", _("Received (UTC)")),
        ("vat", _("VAT number")),
        ("name", _("Company name")),
        ("user", _("Requested by")),
    ]
    headers = [
        {
            "label": label,
            # Clicking the sorted column again reverses it; another column starts ascending.
            "sort": f"-{key}" if sort == key else key,
            "arrow": "▲" if sort == key else "▼" if sort == f"-{key}" else "",
        }
        for key, label in columns
    ]
    return render(request, "checks/check_list.html", {"form": form, "page": page, "headers": headers})
