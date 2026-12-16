from django.contrib import admin
from django.http import HttpResponse
from django.urls import include, path
from django.views.generic import TemplateView

from audit.views import audit_log
from checks.deletion import delete_checks
from checks.listing import check_list
from checks.report import check_report
from checks.views import check_detail, check_form
from config.legal import impressum, privacy
from monitoring.health import health

from .openapi import openapi


def healthz(request):
    """Liveness probe for Render and the uptime monitor (REQ-AVAIL-001): answers without touching the database, so
    frequent calls don't keep Neon's free compute awake. The status of the database and sources is /api/v1/health."""
    return HttpResponse("ok", content_type="text/plain")


urlpatterns = [
    path("", TemplateView.as_view(template_name="home.html"), name="home"),
    path("healthz", healthz, name="healthz"),
    # Linked from the footer of every page (REQ-COMP-001).
    path("privacy/", privacy, name="privacy"),
    path("impressum/", impressum, name="impressum"),
    path("admin/", admin.site.urls),
    path("oidc/", include("mozilla_django_oidc.urls")),
    # POST i18n/setlang/ stores the language picked in the menu (REQ-INT-002).
    path("i18n/", include("django.conf.urls.i18n")),
    path("checks/", check_list, name="check_list"),
    path("checks/new", check_form, name="check_form"),
    path("checks/report", check_report, name="check_report"),
    path("checks/delete", delete_checks, name="delete_checks"),
    path("checks/<uuid:request_id>/", check_detail, name="check_detail"),
    path("api/v1/health", health, name="api_health"),
    path("api/v1/openapi.json", openapi, name="api_openapi"),
    path("audit/", audit_log, name="audit_log"),
    path("api/v1/", include("checks.urls")),
    path("api/v1/", include("accounts.api_urls")),
    path("", include("accounts.urls")),
]
