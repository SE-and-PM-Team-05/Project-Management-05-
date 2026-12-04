from django.conf import settings
from django.core.checks import Tags, Warning, register


@register(Tags.security, deploy=True)
def contact_email_is_set(app_configs, **kwargs):
    """The Impressum and the privacy notice must name a way to contact the operator (REQ-COMP-001, ECG § 5).

    Checked by `manage.py check --deploy`, which CI runs with --fail-level WARNING.
    """
    if settings.CONTACT_EMAIL:
        return []
    return [
        Warning(
            "CONTACT_EMAIL is not set, so the Impressum and the privacy notice show no contact address.",
            hint="Set CONTACT_EMAIL to the team's address (README, Environment variables).",
            id="legal.W001",
        )
    ]
