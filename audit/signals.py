"""Audit every login, successful or not (REQ-FUNC-061).

Django sends `user_logged_in` once per login and `user_login_failed` once per failed `authenticate()` call, whichever
backend was asked, so each attempt gives exactly one entry:

- the admin site's password login: the failed entry names the typed email address, never the password
- Keycloak: the callback authenticates once; a refused account (deactivated user or organization) is named through
  the attribute accounts.backends.KeycloakBackend sets on the request, any other failure (e.g. an unverified email
  address) has no account and stays out of every Org Admin's log
"""

from django.contrib.auth import get_user_model
from django.contrib.auth.signals import user_logged_in, user_login_failed
from django.dispatch import receiver

from . import log

KEYCLOAK_BACKEND = "accounts.backends.KeycloakBackend"
# Set by KeycloakBackend.authenticate when Keycloak confirmed an account that may not log in (REQ-FUNC-010, 014).
REFUSED_USER_ATTRIBUTE = "audit_refused_user"


def login_method(backend_path):
    return "keycloak" if backend_path == KEYCLOAK_BACKEND else "password"


@receiver(user_logged_in, dispatch_uid="audit_login")
def audit_login(sender, request, user, **kwargs):
    log.record_login(user, login_method(getattr(user, "backend", "")))


@receiver(user_login_failed, dispatch_uid="audit_failed_login")
def audit_failed_login(sender, credentials, request=None, **kwargs):
    User = get_user_model()
    email = credentials.get("username") or credentials.get(User.USERNAME_FIELD)
    if email:
        user = User.objects.filter(email__iexact=email.strip()).first()
        log.record_failed_login(email.strip(), "password", user=user)
        return
    refused = getattr(request, REFUSED_USER_ATTRIBUTE, None)
    if refused is not None:
        log.record_failed_login(refused.email, "keycloak", user=refused, reason="inactive")
    else:
        log.record_failed_login("", "keycloak")
