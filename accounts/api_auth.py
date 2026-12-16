"""Bearer-token authentication for the API (SCRUM-71).

A client sends `Authorization: Bearer <token>`. The token is looked up by its SHA-256 hash on every request, so a
revoked or expired token, or a token of a deactivated user or organization, is rejected on the very next call
(REQ-FUNC-023 asks for 60 s). The request then runs as the token's owner with the owner's roles at the time of the
call (REQ-FUNC-021). The rate limit is per user, not per token, and counts check requests only
(accounts.rate_limit, SCRUM-94).
"""

from django.utils import timezone

from .models import ApiToken


def bearer_value(header):
    """The token from an `Authorization: Bearer <token>` header, or None if the header has another form."""
    scheme, _, value = header.strip().partition(" ")
    value = value.strip()
    if scheme.lower() != "bearer" or not value or " " in value:
        return None
    return value


def authenticate_token(value):
    """Return the usable token for `value`, or None.

    None means unknown, revoked, expired or owned by a deactivated user or organization; the caller answers all of
    them with the same 401, so a client learns nothing about which tokens exist.
    """
    token = ApiToken.objects.select_related("user__organization").filter(token_hash=ApiToken.hash_value(value)).first()
    # The user check also covers users deactivated without User.save(), e.g. by QuerySet.update(), and members of
    # a deactivated organization, whose tokens are kept for when it is reactivated (REQ-FUNC-014).
    if token is None or not token.is_active() or not token.user.can_log_in:
        return None
    token.last_used_at = timezone.now()
    ApiToken.objects.filter(pk=token.pk).update(last_used_at=token.last_used_at)
    return token
