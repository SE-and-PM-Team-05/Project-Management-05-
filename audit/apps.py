from django.apps import AppConfig


class AuditConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "audit"

    def ready(self):
        # Connects the login receivers (REQ-FUNC-061).
        from . import signals  # noqa: F401
