"""Partner checks: REST API v1 (REQ-INT-010) and the web form (REQ-FUNC-042)."""

import json
import logging
from dataclasses import replace

from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import Http404, HttpResponse, HttpResponseForbidden, JsonResponse
from django.middleware.csrf import CsrfViewMiddleware
from django.shortcuts import redirect, render
from django.utils.cache import patch_vary_headers
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.views.decorators.csrf import csrf_exempt

from accounts.rate_limit import count_check

from .deletion import deletable_check_requests, delete_check_requests
from .findings import person_findings
from .forms import parse_check_input
from .listing import visible_check_requests
from .models import CheckRequest, CheckRequestResult
from .results import all_checks_passed, utc_now
from .runner import run_checks

logger = logging.getLogger(__name__)

DISCLAIMER = gettext_lazy(
    "Informational only; source data is not guaranteed complete or current. BizPartnerCheck carries no "
    "liability; the contracting decision remains with the customer."
)


def api_error(status, code, message, fields=None):
    """JSON error body with a stable, language-neutral code and a translated message (REQ-INT-012)."""
    error = {"code": code, "message": message}
    if fields:
        error["fields"] = fields
    return JsonResponse({"error": error}, status=status)


def csrf_failure(request):
    """Run Django's CSRF check by hand, so a failure gets a JSON body instead of an HTML page."""
    return CsrfViewMiddleware(lambda r: None).process_view(request, None, (), {})


# CSRF is checked inside the view, after authentication, so an anonymous call gets 401 and not 403.
@csrf_exempt
def create_check(request):
    """Return a JSON 500 instead of Django's HTML error page if anything unexpected fails (REQ-INT-012)."""
    try:
        return _create_check(request)
    except Exception:
        logger.exception("Check request failed")
        return api_error(500, "INTERNAL_ERROR", _("Something went wrong on our side. Please try again later."))


def _create_check(request):
    """POST /api/v1/checks: run all checks for one partner and return the result (UC-04).

    Authentication is a Bearer token (accounts.middleware.ApiTokenMiddleware) or the web session (REQ-INT-011).
    Every accepted request is stored as evidence before the response is sent (REQ-REL-004).
    """
    received_at = utc_now()
    if request.method != "POST":
        # GET is the report (checks.report.checks_collection); nothing else exists on this URL.
        response = api_error(405, "METHOD_NOT_ALLOWED", _("Use POST to start a check or GET to list checks."))
        response["Allow"] = "GET, POST"
        return response
    user = request.user
    if not user.is_authenticated:
        return api_error(401, "NOT_AUTHENTICATED", _("Log in to use the API."))
    # Only Request Users of an organization may start a check (SRS Appendix A, REQ-FUNC-012).
    if not (user.is_request_user and user.organization_id):
        return api_error(403, "PERMISSION_DENIED", _("You need the Request User role to start a check."))
    # Bearer-token calls need no CSRF token: browsers never send the Authorization header on their own.
    if getattr(request, "api_token", None) is None and csrf_failure(request):
        return api_error(403, "CSRF_FAILED", _("Send the CSRF token in the X-CSRFToken header."))

    try:
        data = json.loads(request.body or b"null")
    except ValueError:  # includes UnicodeDecodeError
        return api_error(400, "INVALID_JSON", _("The request body is not valid JSON."))
    try:
        partner, reference = parse_check_input(data)
    except ValidationError as error:
        # Invalid input is rejected before any source is called (REQ-FUNC-030).
        return api_error(400, "INVALID_INPUT", _("Some fields are invalid."), error.message_dict)

    # Counted only now, so invalid input doesn't use up the quota; a refused request runs and stores nothing.
    quota = count_check(user)
    if not quota.allowed:
        response = api_error(429, "RATE_LIMIT_EXCEEDED", rate_limit_message(quota))
        response["Retry-After"] = str(quota.reset_seconds)
    else:
        token = getattr(request, "api_token", None)
        body = run_and_store(user, partner, reference, received_at, CheckRequest.CHANNEL_API, token)
        # JSON by default, also for "*/*"; the page only when the client prefers HTML (REQ-FUNC-046).
        if request.get_preferred_type(["application/json", "text/html"]) == "text/html":
            response = render_result_page(request, body)
        else:
            response = JsonResponse(body, status=200)
    # The same URL answers JSON or HTML depending on Accept, so caches must keep them apart.
    patch_vary_headers(response, ["Accept"])
    response["X-RateLimit-Limit"] = str(quota.limit)
    response["X-RateLimit-Remaining"] = str(quota.remaining)
    response["X-RateLimit-Reset"] = str(quota.reset_seconds)
    return response


def rate_limit_message(quota):
    return _("You have already started %(limit)d checks in the last minute. Try again in %(seconds)d s.") % {
        "limit": quota.limit,
        "seconds": quota.reset_seconds,
    }


def run_and_store(user, partner, reference, received_at, channel, token=None):
    """Run all checks for a validated partner, store the request and return the response body.

    The one check service behind the API and the web form, so both give the same result (REQ-FUNC-042).
    """
    # The organization's own VAT number: the HFU service needs it (REQ-FUNC-034), and it lets VIES return a
    # reference number (REQ-FUNC-050).
    partner = replace(partner, requesting_organization_vat_number=user.organization.vat_number)
    # The web form has no time limit for GISA, so every license is read; the API keeps its budgets
    # (customer decision 03.12.2026, REQ-INT-013, SCRUM-100).
    checks = run_checks(partner, without_budget=("GISA",) if channel == CheckRequest.CHANNEL_WEB else ())
    # Compared in the database only, so they add no source call and no wait (REQ-FUNC-080, REQ-PERF-002).
    findings = person_findings(partner, checks)
    check_request = store_check_request(user, partner, reference, checks, received_at, channel, token, findings)
    # Response shape of SRS Appendix B (REQ-FUNC-045); only the checks implemented so far are listed.
    body = check_request.to_json()
    body["disclaimer"] = str(DISCLAIMER)  # REQ-FUNC-048
    return body


# The form uses the API's field names, so its input goes through the same parse_check_input.
FORM_FIELDS = ["vatNumber", "companyName", "companyRegisterNumber", "address", "reference"]


@login_required
def check_form(request):
    """GET/POST /checks/new: start a check in the browser and get the result page (UC-05, REQ-FUNC-042)."""
    user = request.user
    if not (user.is_request_user and user.organization_id):
        return HttpResponseForbidden(_("You need the Request User role to start a check."))
    values, errors = {}, {}
    if request.method == "POST":
        received_at = utc_now()
        values = {name: request.POST.get(name, "") for name in FORM_FIELDS}
        try:
            partner, reference = parse_check_input(values)
        except ValidationError as error:
            errors = error.message_dict  # nothing is run or stored (REQ-FUNC-030)
        else:
            quota = count_check(user)  # the same per-user limit as the API (REQ-SEC-003)
            if quota.allowed:
                body = run_and_store(user, partner, reference, received_at, CheckRequest.CHANNEL_WEB)
                # POST → redirect → the stored request: reloading the result page never runs and stores the
                # check a second time (SCRUM-90, review of SCRUM-85).
                return redirect("check_detail", request_id=body["requestId"])
            context = {"values": values, "errors": {}, "rate_limited": rate_limit_message(quota)}
            response = render(request, "checks/check_form.html", context, status=429)
            response["Retry-After"] = str(quota.reset_seconds)
            return response
    return render(request, "checks/check_form.html", {"values": values, "errors": errors})


def render_result_page(request, body, **extra):
    """The JSON body as a printable HTML page with the same content (REQ-FUNC-046)."""
    checks = [
        {**check, "details_text": json.dumps(check["details"], indent=2, ensure_ascii=False)}
        if "details" in check
        else check
        for check in body["checks"]
    ]
    return render(request, "checks/result.html", {"body": body, "checks": checks, **extra})


@login_required
def check_detail(request, request_id):
    """GET /checks/<id>/: one stored request with every stored field and who made it (REQ-FUNC-054, UC-06).

    Review Users and Org Admins see every request of their organization; a Request User sees their own
    requests (SRS Appendix A, REQ-FUNC-055), which is where the web form sends them after a check. A request of
    another organization, or another user's request for a plain Request User, answers 404 (REQ-FUNC-013).
    """
    user = request.user
    check_request = find_visible_request(user, request_id)
    if check_request is False:
        # E.g. the Super Admin, who has no organization and never sees request content (REQ-FUNC-063).
        return HttpResponseForbidden(_("You need the Request User, Review User or Org Admin role to see checks."))
    if check_request is None:
        raise Http404
    body = check_request.to_json()
    body["disclaimer"] = str(DISCLAIMER)  # REQ-FUNC-048
    requester = check_request.requested_by
    return render_result_page(
        request,
        body,
        # Who made it (REQ-FUNC-054): the stored name is in the body; the email only while the user exists.
        requester_email=requester.email if requester else None,
        requester_deleted=requester is None,
        back_to_list=user.can_view_check_requests,
        # Org Admins get the delete button (REQ-FUNC-060); it leads to the confirmation page first.
        can_delete=deletable_check_requests(user) is not None,
    )


def find_visible_request(user, request_id):
    """The stored request with this ID if `user` may see it; None if not (or it doesn't exist); False if the user
    may see no requests at all. Same rule as the list (checks.listing.visible_check_requests)."""
    requests = visible_check_requests(user)
    if requests is None:
        return False
    return (
        requests.select_related("organization", "requested_by")
        .prefetch_related("results")
        .filter(pk=request_id)
        .first()
    )


# GET changes nothing, so no CSRF check is needed; DELETE checks CSRF itself for session calls, after authentication.
@csrf_exempt
def api_check_detail(request, request_id):
    """GET /api/v1/checks/{id}: one stored request in the shape of the POST response (SRS 3.3, REQ-FUNC-055).

    Review Users and Org Admins get any request of their organization, Request Users their own; anything else
    answers 404, also for another organization's request (REQ-FUNC-013). JSON by default, the printable page for
    Accept: text/html (REQ-FUNC-046).
    """
    try:
        if request.method not in ("GET", "DELETE"):
            # Stored results are never changed, only deleted as a whole (REQ-FUNC-051).
            response = api_error(405, "METHOD_NOT_ALLOWED", _("Use GET to read a stored check or DELETE to delete it."))
            response["Allow"] = "GET, DELETE"
            return response
        user = request.user
        if not user.is_authenticated:
            return api_error(401, "NOT_AUTHENTICATED", _("Log in to use the API."))
        if request.method == "DELETE":
            return api_delete_check(request, request_id)
        check_request = find_visible_request(user, request_id)
        if check_request is False:
            return api_error(
                403, "PERMISSION_DENIED", _("You need the Request User, Review User or Org Admin role to see checks.")
            )
        if check_request is None:
            return api_error(
                404, "NOT_FOUND", _("No check with this ID that you can see. Check the ID in the list of checks.")
            )
        body = check_request.to_json()
        body["disclaimer"] = str(DISCLAIMER)  # REQ-FUNC-048
        if request.get_preferred_type(["application/json", "text/html"]) == "text/html":
            response = render_result_page(request, body)
        else:
            response = JsonResponse(body)
        patch_vary_headers(response, ["Accept"])
        return response
    except Exception:
        logger.exception("Reading a stored check failed")
        return api_error(500, "INTERNAL_ERROR", _("Something went wrong on our side. Please try again later."))


def api_delete_check(request, request_id):
    """DELETE /api/v1/checks/{id}: delete one stored request completely (SRS 3.1.3, REQ-FUNC-060, REQ-COMP-002).

    Org Admins only (SRS Appendix A); the call itself is the confirmation. Another organization's request, or one
    already deleted, answers 404 (REQ-FUNC-013). Success is 204 without a body; afterwards GET answers 404.
    """
    user = request.user
    requests = deletable_check_requests(user)
    if requests is None:
        return api_error(403, "PERMISSION_DENIED", _("Only Org Admins can delete checks."))
    if getattr(request, "api_token", None) is None and csrf_failure(request):
        return api_error(403, "CSRF_FAILED", _("Send the CSRF token in the X-CSRFToken header."))
    if not delete_check_requests(user, requests.filter(pk=request_id)):
        return api_error(
            404, "NOT_FOUND", _("No check with this ID that you can see. Check the ID in the list of checks.")
        )
    return HttpResponse(status=204)


def store_check_request(user, partner, reference, checks, received_at, channel, token=None, findings=()):
    """Store the request with all its results, or nothing (REQ-REL-004, REQ-FUNC-041).

    A database error propagates, so the caller answers with 500 and no partial record remains. The sources
    are queried before the transaction starts, so it stays short.
    """
    with transaction.atomic():
        check_request = CheckRequest.objects.create(
            organization=user.organization,
            requested_by=user,
            requested_by_name=user.get_full_name() or user.email,
            channel=channel,
            # The token's name, never its value (REQ-FUNC-045, REQ-FUNC-050); empty for web-session calls.
            token_name=token.name if token else "",
            vat_number=partner.vat_number,
            company_name=partner.company_name,
            company_register_number=partner.company_register_number,
            address=partner.address,
            reference=reference,
            received_at=received_at,
            completed_at=utc_now(),
            # Stored, not worked out on every read, so the evidence never changes (REQ-FUNC-047, REQ-FUNC-051).
            all_checks_passed=all_checks_passed([result.to_json() for result in checks]),
            # Next to the summary, never part of it (REQ-FUNC-082).
            findings=list(findings),
        )
        CheckRequestResult.objects.bulk_create(
            CheckRequestResult(
                request=check_request,
                position=position,
                check_name=result.check,
                result=result.result,
                reason=result.reason or "",
                source=result.source,
                data_timestamp=result.data_timestamp,
                stale=result.stale,
                details=result.details,
            )
            for position, result in enumerate(checks)
        )
    return check_request
