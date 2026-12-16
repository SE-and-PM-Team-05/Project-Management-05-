"""The privacy notice and the Impressum, linked from the footer of every page (REQ-COMP-001).

The operator's name, address and contact email come from settings (LEGAL_* environment variables), so they can be
set on the host without committing anybody's address.
"""

from django.conf import settings
from django.shortcuts import render


def operator():
    return {
        "name": settings.LEGAL_OPERATOR_NAME,
        "address": settings.LEGAL_OPERATOR_ADDRESS,
        "email": settings.LEGAL_CONTACT_EMAIL,
    }


def privacy(request):
    return render(request, "legal/privacy.html", {"operator": operator()})


def impressum(request):
    return render(request, "legal/impressum.html", {"operator": operator()})
