"""Django settings for BizPartnerCheck.

Every value that differs between environments comes from an environment
variable (REQ-INST-001, REQ-PORT-001). All variables are listed in README.md
and .env.example.
"""

import os
from pathlib import Path
from urllib.parse import parse_qsl, unquote, urlparse

from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent


def load_env_file(path):
    """Read KEY=value lines from a local .env file; real environment variables win."""
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip())


load_env_file(BASE_DIR / ".env")


def env_bool(name, default=False):
    return os.environ.get(name, str(default)).lower() in ("1", "true", "yes")


def parse_database_url(url):
    """Turn postgres://user:password@host:port/name?option=value into Django's DATABASES entry.

    Query options such as Neon's ?sslmode=require are passed on to the PostgreSQL driver.
    """
    parts = urlparse(url)
    if parts.scheme not in ("postgres", "postgresql"):
        raise ImproperlyConfigured("DATABASE_URL must start with postgres:// or postgresql://")
    return {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": unquote(parts.path.lstrip("/")),
        "USER": unquote(parts.username or ""),
        "PASSWORD": unquote(parts.password or ""),
        "HOST": parts.hostname or "",
        "PORT": str(parts.port or ""),
        "CONN_MAX_AGE": 60,
        # Neon suspends idle databases: check a reused connection before handing it out.
        "CONN_HEALTH_CHECKS": True,
        # Neon's pooled endpoint (PgBouncer, transaction mode) doesn't support server-side cursors.
        "DISABLE_SERVER_SIDE_CURSORS": True,
        "OPTIONS": dict(parse_qsl(parts.query)),
    }


DEBUG = env_bool("DJANGO_DEBUG")

SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY")
if not SECRET_KEY:
    if not DEBUG:
        raise ImproperlyConfigured("DJANGO_SECRET_KEY must be set when DJANGO_DEBUG is off")
    SECRET_KEY = "insecure-local-development-key"

ALLOWED_HOSTS = [h for h in os.environ.get("DJANGO_ALLOWED_HOSTS", "").split(",") if h]
if DEBUG:
    ALLOWED_HOSTS += ["localhost", "127.0.0.1"]
# Render sets this to the service's onrender.com address.
if os.environ.get("RENDER_EXTERNAL_HOSTNAME"):
    ALLOWED_HOSTS.append(os.environ["RENDER_EXTERNAL_HOSTNAME"])
CSRF_TRUSTED_ORIGINS = [f"https://{h}" for h in ALLOWED_HOSTS if h not in ("localhost", "127.0.0.1")]

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "mozilla_django_oidc",
    "accounts",
    "checks",
    "monitoring",
    "audit",
]

MIDDLEWARE = [
    # First, so every request gets an ID and one log line with its final status (REQ-OBS-001, REQ-OBS-003).
    "monitoring.middleware.RequestLogMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    # Outside everything that can answer an API call (CSRF, password change, tokens, views), so every call under /api/
    # is audited with the status the client got (REQ-FUNC-061).
    "audit.middleware.ApiAuditMiddleware",
    # German or English from the language switch (cookie), else the browser's Accept-Language (REQ-INT-001).
    "django.middleware.locale.LocaleMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "accounts.middleware.ForcePasswordChangeMiddleware",
    # After the password-change redirect, which is for web sessions only; Bearer tokens work on /api/ (REQ-INT-011).
    "accounts.middleware.ApiTokenMiddleware",
    # After both kinds of authentication: adds the user's organization ID to the log lines (REQ-OBS-001).
    "monitoring.middleware.OrganizationLogMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"

# PostgreSQL everywhere. Locally the default connects over the Unix socket as
# the current OS user to a database called "bizpartnercheck".
DATABASES = {"default": parse_database_url(os.environ.get("DATABASE_URL", "postgres:///bizpartnercheck"))}

AUTH_USER_MODEL = "accounts.User"
# Users log in through Keycloak (OpenID Connect). Django's email + password login, refusing locked accounts
# (REQ-SEC-004), is only used by the admin site, so the Super Admin can get in when Keycloak is down.
AUTHENTICATION_BACKENDS = ["accounts.backends.KeycloakBackend", "accounts.backends.LockoutBackend"]
LOGIN_URL = "oidc_authentication_init"
LOGIN_REDIRECT_URL = "home"
LOGOUT_REDIRECT_URL = "home"

# The Keycloak realm, e.g. https://auth.example.com/realms/bizpartnercheck. See "Keycloak" in README.md.
KEYCLOAK_REALM_URL = os.environ.get("KEYCLOAK_REALM_URL", "http://localhost:8080/realms/bizpartnercheck").rstrip("/")
OIDC_RP_CLIENT_ID = os.environ.get("KEYCLOAK_CLIENT_ID", "bizpartnercheck")
OIDC_RP_CLIENT_SECRET = os.environ.get("KEYCLOAK_CLIENT_SECRET", "")
if not OIDC_RP_CLIENT_SECRET and not DEBUG:
    raise ImproperlyConfigured("KEYCLOAK_CLIENT_SECRET must be set when DJANGO_DEBUG is off")
OIDC_RP_SIGN_ALGO = "RS256"
OIDC_RP_SCOPES = "openid email profile"
OIDC_OP_AUTHORIZATION_ENDPOINT = f"{KEYCLOAK_REALM_URL}/protocol/openid-connect/auth"
OIDC_OP_TOKEN_ENDPOINT = f"{KEYCLOAK_REALM_URL}/protocol/openid-connect/token"
OIDC_OP_USER_ENDPOINT = f"{KEYCLOAK_REALM_URL}/protocol/openid-connect/userinfo"
OIDC_OP_JWKS_ENDPOINT = f"{KEYCLOAK_REALM_URL}/protocol/openid-connect/certs"
OIDC_OP_LOGOUT_ENDPOINT = f"{KEYCLOAK_REALM_URL}/protocol/openid-connect/logout"
# Logging out of the app also ends the Keycloak session; the stored ID token lets Keycloak skip its confirmation page.
OIDC_OP_LOGOUT_URL_METHOD = "accounts.backends.keycloak_logout_url"
OIDC_STORE_ID_TOKEN = True
OIDC_AUTHENTICATE_CLASS = "accounts.views.KeycloakLoginView"

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "en"  # also the fallback for every language other than German (REQ-INT-001)
LANGUAGES = [("en", "English"), ("de", "Deutsch")]
LOCALE_PATHS = [BASE_DIR / "locale"]
# The manual language choice is kept for a year, so it survives logout and login (REQ-INT-002).
LANGUAGE_COOKIE_AGE = 365 * 24 * 60 * 60
TIME_ZONE = "Europe/Vienna"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
# static/css/app.css: the one stylesheet for every page (SCRUM-75).
STATICFILES_DIRS = [BASE_DIR / "static"]
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"},
}

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# Nothing uses the cache at the moment: the failed-login count (REQ-SEC-004) moved to its own table,
# accounts.LoginFailure, so it can be raised in one atomic step (SCRUM-54). The database cache stays configured,
# and its table is still created once per database with `python manage.py createcachetable`.
CACHES = {"default": {"BACKEND": "django.core.cache.backends.db.DatabaseCache", "LOCATION": "django_cache"}}

# A session ends after 8 h without activity (REQ-SEC-006): every request renews the 8 h. The session and CSRF
# cookies are HttpOnly / SameSite=Lax by Django's defaults, and Secure outside debug mode (below).
SESSION_COOKIE_AGE = 8 * 60 * 60
SESSION_SAVE_EVERY_REQUEST = True

# Email: printed to the console unless an SMTP server is configured.
EMAIL_HOST = os.environ.get("EMAIL_HOST", "")
if EMAIL_HOST:
    EMAIL_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
    EMAIL_PORT = int(os.environ.get("EMAIL_PORT", "587"))
    EMAIL_HOST_USER = os.environ.get("EMAIL_HOST_USER", "")
    EMAIL_HOST_PASSWORD = os.environ.get("EMAIL_HOST_PASSWORD", "")
    EMAIL_USE_TLS = True
    # Without a timeout a blocked SMTP port makes the request hang (README: Render's free plan blocks 587).
    EMAIL_TIMEOUT = 10
else:
    EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"
DEFAULT_FROM_EMAIL = os.environ.get("DEFAULT_FROM_EMAIL", "BizPartnerCheck <noreply@localhost>")
# Who gets the alert emails (REQ-OBS-003): failed syncs and 5xx answers. Comma-separated; empty means alerts are only
# written to the log and to /admin/ → Alerts.
ALERT_EMAILS = [a.strip() for a in os.environ.get("ALERT_EMAILS", "").split(",") if a.strip()]

# Who operates the service, shown in the Impressum and as the controller in the privacy notice (REQ-COMP-001).
# Set on the host, so no personal address is committed; the pages say "not configured" while one is empty.
LEGAL_OPERATOR_NAME = os.environ.get("LEGAL_OPERATOR_NAME", "")
LEGAL_OPERATOR_ADDRESS = os.environ.get("LEGAL_OPERATOR_ADDRESS", "").replace("\\n", "\n")
LEGAL_CONTACT_EMAIL = os.environ.get("LEGAL_CONTACT_EMAIL", "")

# HTTPS only outside local development (REQ-SEC-001). The managed host ends
# TLS at its proxy and passes the original scheme in X-Forwarded-Proto.
if not DEBUG:
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SECURE_SSL_REDIRECT = True
    SECURE_HSTS_SECONDS = 31536000
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
SECURE_REDIRECT_EXEMPT = [r"^healthz$"]
# HSTS preload is hard to undo and needs our own domain; revisit once it exists.
SILENCED_SYSTEM_CHECKS = ["security.W021"]

# One JSON object per line on stdout, with request ID and organization ID and without secrets (REQ-OBS-001,
# REQ-SEC-007; monitoring/logs.py). The host keeps stdout as the log: 7 days on Render's Hobby plan (REQ-OBS-001 allows
# at most 30). gunicorn's own lines use the same formatter (gunicorn.conf.py).
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"json": {"()": "monitoring.logs.JsonFormatter"}},
    "handlers": {"console": {"class": "logging.StreamHandler", "formatter": "json"}},
    "root": {"handlers": ["console"], "level": os.environ.get("DJANGO_LOG_LEVEL", "INFO")},
    # Django's own handlers would print plain-text duplicates in debug mode; its records go to the root handler.
    "loggers": {"django": {"handlers": [], "propagate": True}},
}
