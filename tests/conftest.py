import pytest


@pytest.fixture(autouse=True)
def test_settings(settings):
    # Tests run without collectstatic, so skip the hashed-file manifest.
    settings.STORAGES = {
        **settings.STORAGES,
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    }
    # The test client speaks plain HTTP; the HTTPS redirect is covered by `check --deploy` in CI.
    settings.SECURE_SSL_REDIRECT = False


@pytest.fixture(autouse=True)
def no_register_keys(monkeypatch):
    # settings.py loads .env, so a developer's real keys would let tests call Firmenbuch and GISA.
    # Tests that need a key set their own.
    monkeypatch.delenv("FIRMENBUCH_API_KEY", raising=False)
    monkeypatch.delenv("GISA_API_KEY", raising=False)


@pytest.fixture(autouse=True)
def no_alert_emails(settings):
    # A developer's .env may set ALERT_EMAILS; tests that check alert emails set their own. The 5xx window is kept
    # per process, so each test starts with an empty one (REQ-OBS-003).
    from monitoring import alerts

    settings.ALERT_EMAILS = []
    alerts.error_rate_window.clear()
    alerts._claimed.clear()
