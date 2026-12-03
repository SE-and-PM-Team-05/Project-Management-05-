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
