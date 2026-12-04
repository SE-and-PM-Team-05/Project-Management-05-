"""Data inventory and transactional email only (REQ-COMP-001, REQ-COMP-006, docs/compliance.md)."""

import ast
from pathlib import Path

import pytest
from django.apps import apps

ROOT = Path(__file__).resolve().parent.parent
INVENTORY = (ROOT / "docs" / "compliance.md").read_text(encoding="utf-8")
APPS = ("accounts", "checks", "monitoring")
# Everything in Django that sends email.
MAIL_FUNCTIONS = {
    "send_mail",
    "send_mass_mail",
    "mail_admins",
    "mail_managers",
    "EmailMessage",
    "EmailMultiAlternatives",
}
# The only places allowed to send email, and what they send (docs/compliance.md, "Emails are transactional only").
ALLOWED_SENDERS = {
    ("accounts/views.py", "invite_member"),  # invitation to an organization
    ("monitoring/alerts.py", "notify"),  # alert to the team (REQ-OBS-003)
}


def stored_fields():
    """`Model.field` for every field stored by the project's own models, including many-to-many tables."""
    for label in APPS:
        for model in apps.get_app_config(label).get_models():
            for field in model._meta.get_fields():
                if field.concrete or (field.many_to_many and not field.auto_created):
                    yield f"{model.__name__}.{field.name}"


@pytest.mark.parametrize("field", sorted(stored_fields()))
def test_every_stored_field_is_in_the_data_inventory(field):
    """REQ-COMP-001: a new field needs a row in docs/compliance.md saying whether it is personal, why it is needed and
    how long it is kept; the privacy notice is written from that list."""
    assert f"`{field}`" in INVENTORY, f"add `{field}` to the data inventory in docs/compliance.md"


def mail_calls():
    """(file, enclosing function) of every call to a Django mail function in the project's code."""
    for path in sorted(ROOT.rglob("*.py")):
        relative = path.relative_to(ROOT).as_posix()
        if relative.startswith(("tests/", ".venv/", "venv/")) or "/migrations/" in relative:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for function in [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)]:
            for node in ast.walk(function):
                if isinstance(node, ast.Call):
                    name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
                    if name in MAIL_FUNCTIONS:
                        yield relative, function.name


def test_only_transactional_emails_are_sent():
    """REQ-COMP-006: the app sends only invitations (to the invited person) and alerts (to the team); verification
    and password reset come from Keycloak. A new place that sends email must be added to docs/compliance.md first."""
    found = set(mail_calls())
    assert found == ALLOWED_SENDERS
