from django.apps import AppConfig


class LegalConfig(AppConfig):
    name = "legal"

    def ready(self):
        from . import checks  # noqa: F401  (registers the system check)
