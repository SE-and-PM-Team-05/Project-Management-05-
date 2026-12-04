"""Privacy notice and Impressum, linked from every page (REQ-COMP-001, templates/base.html and admin/base_site.html).

Public: they must be readable before anybody logs in or registers. The operator's details come from settings, so
they are changed per environment without editing the text (README, Environment variables).
"""

from django.conf import settings
from django.shortcuts import render


def operator():
    return {
        "name": settings.OPERATOR_NAME,
        "address": settings.OPERATOR_ADDRESS,
        "email": settings.CONTACT_EMAIL,
    }


def privacy(request):
    return render(request, "legal/privacy.html", {"operator": operator()})


def imprint(request):
    return render(request, "legal/imprint.html", {"operator": operator()})
