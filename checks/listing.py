"""The list of an organization's stored check requests, with filters, sorting and paging (REQ-FUNC-052, SCRUM-89).

The filtering lives in `filter_check_requests`, apart from the web view, so the report export (REQ-FUNC-053) and
the API list can reuse it. Every query starts from the requesting user's organization (REQ-FUNC-013).
"""

from datetime import UTC, date, datetime, time, timedelta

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
    # A plain text field: an unknown key (e.g. from an old bookmark) falls back to the default order in
    # sort_check_requests instead of making the whole form invalid.
    sort = forms.CharField(required=False, max_length=20, widget=forms.HiddenInput)

    def clean_vat_number(self):
        # Same normalization as the check input (REQ-FUNC-030), so "atu 123" finds ATU12345678.
        return normalize_vat_number(self.cleaned_data["vat_number"])

    def clean(self):
        cleaned = super().clean()
        date_from, date_to = cleaned.get("date_from"), cleaned.get("date_to")
        if date_from and date_to and date_from > date_to:
            self.add_error("date_to", _("The end date must not be before the start date."))
        if cleaned.get("check_name") and not cleaned.get("result"):
            # Under the check, which is the field that has no effect without a result (SCRUM-98).
            self.add_error("check_name", _("Choose the result to look for in this check."))
        return cleaned


def visible_check_requests(user):
    """The stored requests `user` may see, or None if they may see none (SRS Appendix A, REQ-FUNC-013).

    Review Users and Org Admins: every request of their organization. Request Users without either role: only the
    requests they made themselves (REQ-FUNC-055). Everyone else, including the Super Admin (REQ-FUNC-063): None.
    The list, the report, the detail page and the API all start from here, so they apply the same rule.
    """
    if not user.can_view_check_requests:
        return None
    requests = CheckRequest.objects.filter(organization=user.organization)
    if user.can_view_organization_requests:
        return requests
    return requests.filter(requested_by=user)


def is_valid_sort(sort):
    """True for a key of SORT_FIELDS, optionally with a leading "-"."""
    return sort.removeprefix("-") in SORT_FIELDS


class ReportFilterForm(CheckListFilterForm):
    """The filters of the report (REQ-FUNC-053): like the list, but an unknown sort key is an error (SCRUM-98).

    The list stays lenient, so an old bookmark still opens it; a report is evidence, and its "sort" must say
    how it was really sorted.
    """

    def clean_sort(self):
        sort = self.cleaned_data["sort"]
        if sort and not is_valid_sort(sort):
            keys = ", ".join(f"{key}, -{key}" for key in SORT_FIELDS)
            raise forms.ValidationError(_("Unknown sort key. Use one of: %(keys)s.") % {"keys": keys})
        return sort


def start_of_day_utc(day):
    return datetime.combine(day, time.min, tzinfo=UTC)


def filter_check_requests(queryset, filters):
    """Narrow `queryset` (already scoped to one organization) by the cleaned filters of CheckListFilterForm.

    - date range: by received_at; both dates are UTC days and inclusive
    - VAT number, company name, requesting user: case-insensitive "contains"
    - company name: the typed name, or a name a source registered for the partner (details.registeredName of any
      result, e.g. VIES in nameMatchesVat), so checks started with only a VAT number are found by name too
      (SCRUM-46 note, REQ-FUNC-030, REQ-FUNC-032)
    - requesting user: the stored name (kept even after the user is deleted) or the user's email address
    - result: requests with at least one check with this result, or with this result in the chosen check
    """
    if filters.get("date_from"):
        queryset = queryset.filter(received_at__gte=start_of_day_utc(filters["date_from"]))
    # date.max has no next day; "up to the last possible day" is no limit at all.
    if filters.get("date_to") and filters["date_to"] < date.max:
        queryset = queryset.filter(received_at__lt=start_of_day_utc(filters["date_to"] + timedelta(days=1)))
    if filters.get("vat_number"):
        queryset = queryset.filter(vat_number__icontains=filters["vat_number"])
    if filters.get("company_name"):
        name = filters["company_name"].strip()
        registered = CheckRequestResult.objects.filter(request=OuterRef("pk"), details__registeredName__icontains=name)
        queryset = queryset.filter(Q(company_name__icontains=name) | Exists(registered))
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
    """Order by a key of SORT_FIELDS, "-" for descending; unknown or empty keys fall back to newest first."""
    sort = sort or DEFAULT_SORT
    field = SORT_FIELDS.get(sort.lstrip("-"))
    if field is None:
        sort, field = DEFAULT_SORT, SORT_FIELDS[DEFAULT_SORT.lstrip("-")]
    ordering = [f"-{field}" if sort.startswith("-") else field]
    return queryset.order_by(*ordering, "-received_at", "id"), sort


@login_required
def check_list(request):
    """GET /checks/: check requests with filters, sorting and paging (REQ-FUNC-052).

    Review Users and Org Admins see the whole organization's; Request Users their own (REQ-FUNC-055).
    """
    user = request.user
    organization_requests = visible_check_requests(user)
    if organization_requests is None:
        return HttpResponseForbidden(_("You need the Request User, Review User or Org Admin role to see checks."))

    form = CheckListFilterForm(request.GET)
    page = None
    sort = DEFAULT_SORT
    if form.is_valid():
        queryset = filter_check_requests(organization_requests, form.cleaned_data)
        queryset, sort = sort_check_requests(queryset, form.cleaned_data["sort"])
        page = Paginator(queryset.prefetch_related("results"), PAGE_SIZE).get_page(request.GET.get("page"))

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
    context = {
        "form": form,
        "page": page,
        "headers": headers,
        # The report rejects unknown sort keys, so its links carry the order really applied; no sort stays none.
        "report_sort": sort if request.GET.get("sort") else None,
        "own_only": not user.can_view_organization_requests,
        # Org Admins can delete a selection or a date range (REQ-FUNC-060, SCRUM-103).
        "can_delete": user.is_org_admin,
    }
    if context["can_delete"]:
        from .deletion import DateRangeForm  # deletion imports this module

        context["delete_form"] = DateRangeForm()
    if page is not None and not page.paginator.count:
        # Tells "nothing checked yet" apart from "no match"; only asked when the filtered list is empty.
        context["has_any_request"] = organization_requests.exists()
    return render(request, "checks/check_list.html", context)
