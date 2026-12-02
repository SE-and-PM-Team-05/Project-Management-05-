from django.urls import path

from . import report, views

urlpatterns = [
    # GET lists the stored requests as one report (SCRUM-91), POST starts a check.
    path("checks", report.checks_collection, name="api_create_check"),
    path("checks/<uuid:request_id>", views.api_check_detail, name="api_check_detail"),
]
