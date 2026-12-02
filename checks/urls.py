from django.urls import path

from . import report

urlpatterns = [
    # GET lists the stored requests as one report (SCRUM-91), POST starts a check.
    path("checks", report.checks_collection, name="api_create_check"),
]
