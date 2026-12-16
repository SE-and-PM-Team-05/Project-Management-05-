"""`{% result_badge result check_name %}`: a check result as text, colour and symbol (SCRUM-75, REQ-INT-004).

The colour says whether the result is the check's expected value (SRS 3.2.4), because TRUE is not always good
(listedAsFakeCompany). The symbol and a hidden word for screen readers say the same, so colour is never the only
sign. The stored value (TRUE, FALSE, UNKNOWN, NOT_APPLICABLE) is always shown as text.
"""

from django import template
from django.utils.html import format_html
from django.utils.translation import gettext as _
from django.utils.translation import gettext_noop

from checks.results import EXPECTED_VALUES, INFORMATIONAL_CHECKS, NOT_APPLICABLE, UNKNOWN

register = template.Library()


def tone(result, check_name):
    """ok, bad, unknown or neutral (not applicable or informational, e.g. onHfuList)."""
    if result == UNKNOWN:
        return "unknown"
    if result == NOT_APPLICABLE or check_name in INFORMATIONAL_CHECKS:
        return "neutral"
    # A check without an expected value counts as failed, as in all_checks_passed().
    return "ok" if result == EXPECTED_VALUES.get(check_name) else "bad"


# Symbol and meaning per tone; the meaning is translated only for the badge shown (the report has 1000s of them).
BADGES = {
    "ok": ("✓", gettext_noop("as expected")),
    "bad": ("✗", gettext_noop("not as expected")),
    "unknown": ("?", gettext_noop("could not be checked")),
    "neutral": ("–", gettext_noop("for information only")),
}


@register.simple_tag
def result_badge(result, check_name):
    kind = tone(result, check_name)
    symbol, meaning = BADGES[kind]
    return format_html(
        '<span class="result result-{}"><span aria-hidden="true">{}</span> {}'
        '<span class="visually-hidden"> ({})</span></span>',
        kind,
        symbol,
        result,
        _(meaning),
    )
