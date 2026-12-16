"""SCRUM-74: the ER diagram in the README and the SRS (Appendix H) matches the models."""

from pathlib import Path

from django.apps import apps
from django.conf import settings

from accounts.management.commands.er_diagram import DOCUMENTS, END, START, diagram, own_models


def block_in(name):
    text = (Path(settings.BASE_DIR) / name).read_text(encoding="utf-8")
    return text.split(START, 1)[1].split(END, 1)[0].strip()


def test_req_maint_001_er_diagram_in_readme_and_srs_is_up_to_date():
    """REQ-MAINT-001, REQ-CM-001: the diagrams in the README and the SRS are the ones the models give today.

    If this fails, a table was added or changed: run `python manage.py er_diagram --write` and commit the result.
    """
    expected = diagram().strip()
    for name in DOCUMENTS:
        assert block_in(name) == expected, f"{name}: run python manage.py er_diagram --write"


def test_req_maint_001_er_diagram_draws_every_own_table_with_its_relations():
    """REQ-MAINT-001: every own table is drawn, CheckRequest 1–n CheckRequestResult and Organization 1–n User."""
    text = diagram()
    for model in own_models():
        assert f"    {model.__name__} {{" in text
    assert "CheckRequest ||--o{ CheckRequestResult : request" in text
    assert "Organization |o--o{ User : organization" in text


def test_req_func_051_evidence_tables_are_marked_immutable():
    """REQ-FUNC-051: CheckRequest and CheckRequestResult are marked as immutable evidence."""
    text = diagram()
    assert 'uuid id PK "immutable evidence"' in text  # CheckRequest
    result = text.split("CheckRequestResult {", 1)[1]
    assert result.splitlines()[1].strip() == 'bigint id PK "immutable evidence"'


def test_req_maint_001_django_tables_are_listed_not_drawn():
    """REQ-MAINT-001: Django's built-in tables are named in one line and not drawn as entities."""
    text = diagram()
    builtin = text.split("Django's built-in tables (not drawn): ", 1)[1]
    for table in ("django_session", "auth_permission", "django_cache", "django_migrations"):
        assert f"`{table}`" in builtin
        assert f"    {table} {{" not in text
    assert all(model in own_models() for model in apps.get_app_config("checks").get_models())
