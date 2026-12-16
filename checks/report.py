"""The filtered list of check requests as one report, in JSON or printable HTML (REQ-FUNC-053, SCRUM-91).

One call returns every matching request, not a page: in the browser at /checks/report (with the filters of the
check list, SCRUM-89) and for customer software at GET /api/v1/checks (SRS 3.3: "the one report"). Both use the
filters of checks.listing and start from the requesting user's organization (REQ-FUNC-013).
"""

import logging

from django.contrib.auth.decorators import login_required
from django.http import HttpResponseForbidden, JsonResponse
from django.shortcuts import render
from django.utils.cache import patch_vary_headers
from django.utils.translation import gettext as _
from django.views.decorators.csrf import csrf_exempt

from .listing import ReportFilterForm, filter_check_requests, sort_check_requests, visible_check_requests
from .results import format_utc, utc_now
from .views import DISCLAIMER, api_error, create_check

logger = logging.getLogger(__name__)

# Query parameter of the API → field of CheckListFilterForm. The API uses camelCase like its JSON (SRS 3.3);
# the web report takes the form's own names, so the list's filter form can link to it unchanged.
API_PARAMETERS = {
    "from": "date_from",
    "to": "date_to",
    "vatNumber": "vat_number",
    "companyName": "company_name",
    "requestedBy": "requested_by",
    "check": "check_name",
    "result": "result",
    "sort": "sort",
}
FORM_TO_API = {field: parameter for parameter, field in API_PARAMETERS.items()}


def report_requests(requests, filters):
    """Every request in `requests` (what the user may see) that matches the cleaned filters, sorted, with what
    to_json() reads.

    Results and the organization are loaded in two extra queries in total, not one per request, so 1,000 rows
    stay well within 2 s (REQ-PERF-003).
    """
    queryset = filter_check_requests(requests, filters)
    queryset, sort = sort_check_requests(queryset, filters.get("sort"))
    return queryset.select_related("organization").prefetch_related("results"), sort


def applied_filters(filters):
    """The filters that were used, with the API's names and normalized values, for the report header."""
    applied = {}
    for field, value in filters.items():
        if field == "sort" or value in ("", None):
            continue
        applied[FORM_TO_API[field]] = value.isoformat() if hasattr(value, "isoformat") else value
    return applied


def build_report(user, filters):
    """The report body: when and for whom it was made, the filters, and every matching request (REQ-FUNC-053).

    Each request has the shape of SRS Appendix B (CheckRequest.to_json), with the stored allChecksPassed. "scope"
    says whether it covers the whole organization or only the user's own requests (REQ-FUNC-055).
    """
    requests, sort = report_requests(visible_check_requests(user), filters)
    entries = [check_request.to_json() for check_request in requests]
    return {
        "generatedAt": format_utc(utc_now()),
        "organization": user.organization.name,
        "scope": "organization" if user.can_view_organization_requests else "own",
        "filters": applied_filters(filters),
        "sort": sort,
        "count": len(entries),
        "requests": entries,
        "disclaimer": str(DISCLAIMER),  # REQ-FUNC-048
    }


def render_report_page(request, report, status=200):
    return render(request, "checks/report.html", {"report": report}, status=status)


@login_required
def check_report(request):
    """GET /checks/report: the check list's filtered requests as one printable page, or as JSON with
    ?format=json (REQ-FUNC-053). The same requests as the list: Request Users get their own (REQ-FUNC-055)."""
    user = request.user
    if not user.can_view_check_requests:
        return HttpResponseForbidden(_("You need the Request User, Review User or Org Admin role to see checks."))
    as_json = request.GET.get("format") == "json"
    form = ReportFilterForm(request.GET)
    if not form.is_valid():
        if as_json:
            fields = {field: [str(message) for message in messages] for field, messages in form.errors.items()}
            return api_error(400, "INVALID_INPUT", _("Some filters are invalid."), fields)
        return render(request, "checks/report.html", {"errors": form.errors}, status=400)

    report = build_report(user, form.cleaned_data)
    if not as_json:
        return render_report_page(request, report)
    response = JsonResponse(report, json_dumps_params={"ensure_ascii": False})
    # A file to keep as audit evidence, named after the moment it was made.
    stamp = report["generatedAt"].replace("-", "").replace(":", "")
    response["Content-Disposition"] = f'attachment; filename="bizpartnercheck-report-{stamp}.json"'
    return response


def _list_checks(request):
    """GET /api/v1/checks: every matching request as one report (REQ-FUNC-053, SRS 3.3).

    Parameters: from, to (YYYY-MM-DD, inclusive UTC days), vatNumber, companyName, requestedBy, check, result,
    sort. JSON by default; printable HTML when the client prefers text/html, like POST (REQ-FUNC-046).
    """
    user = request.user
    if not user.is_authenticated:
        return api_error(401, "NOT_AUTHENTICATED", _("Log in to use the API."))
    # Review Users and Org Admins get the organization's requests, Request Users their own (REQ-FUNC-055).
    if not user.can_view_check_requests:
        return api_error(
            403, "PERMISSION_DENIED", _("You need the Request User, Review User or Org Admin role to list checks.")
        )
    unknown = sorted(set(request.GET) - set(API_PARAMETERS))
    if unknown:
        # An ignored misspelt filter would silently return too many requests.
        known = ", ".join(API_PARAMETERS)
        fields = {name: [_("Unknown parameter. Use one of: %(names)s.") % {"names": known}] for name in unknown}
        return api_error(400, "INVALID_INPUT", _("Some parameters are invalid."), fields)
    form = ReportFilterForm({field: request.GET.get(parameter, "") for parameter, field in API_PARAMETERS.items()})
    if not form.is_valid():
        fields = {
            FORM_TO_API.get(field, field): [str(message) for message in messages]
            for field, messages in form.errors.items()
        }
        return api_error(400, "INVALID_INPUT", _("Some parameters are invalid."), fields)

    report = build_report(user, form.cleaned_data)
    if request.get_preferred_type(["application/json", "text/html"]) == "text/html":
        response = render_report_page(request, report)
    else:
        response = JsonResponse(report)
    patch_vary_headers(response, ["Accept"])
    return response


# CSRF for POST is checked inside create_check, after authentication; GET changes nothing.
@csrf_exempt
def checks_collection(request):
    """/api/v1/checks: GET lists the stored requests as one report, POST starts a check (SRS 3.3)."""
    if request.method != "GET":
        return create_check(request)
    try:
        return _list_checks(request)
    except Exception:
        logger.exception("Check report failed")
        return api_error(500, "INTERNAL_ERROR", _("Something went wrong on our side. Please try again later."))
