"""Writing and describing audit entries (REQ-FUNC-061, REQ-SEC-007).

Every audited action calls exactly one `record_…` function here, so each action creates exactly one entry and this
module alone decides what an entry contains: who, which organization, a target and a few details. Never pass
passwords, token values, request bodies, query strings or check request content (VAT numbers, company names) in.
"""

import logging

from django.utils.translation import gettext as _
from django.utils.translation import ngettext

from .models import AuditEntry

logger = logging.getLogger(__name__)

Action = AuditEntry.Action

ROLE_FIELDS = [
    ("is_org_admin", "Org Admin"),
    ("is_request_user", "Request User"),
    ("is_review_user", "Review User"),
]


def roles_of(user_or_invitation):
    """Role names as in SRS 2.5; they stay English in both languages."""
    return [name for field, name in ROLE_FIELDS if getattr(user_or_invitation, field)]


def member_state(member):
    """What edit, deactivate and reactivate can change, taken before the change to compare with afterwards."""
    return {
        "roles": roles_of(member),
        "is_active": member.is_active,
        "name": (member.first_name, member.last_name),
        "organization_id": member.organization_id,
    }


def token_label(token):
    """A token by its name and visible prefix, which the token pages show too; never its value (REQ-SEC-007)."""
    return f"{token.name} ({token.prefix}…)"


def actor_email(user):
    return user.email if user is not None and user.is_authenticated else ""


def record(action, *, organization_id, actor="", target="", details=None):
    return AuditEntry.objects.create(
        action=action,
        organization_id=organization_id,
        actor_email=actor[:254],
        target=target[:300],
        details=details or {},
    )


# --- Logins ---


def record_login(user, method):
    """A successful login; `method` is "keycloak" or "password" (the admin site)."""
    return record(
        Action.LOGIN_SUCCEEDED, organization_id=user.organization_id, actor=user.email, details={"method": method}
    )


def record_failed_login(email, method, user=None, reason=""):
    """A failed login. `user` is the matching account, if any, so its Org Admin sees the attempt.

    `email` is what was typed on the admin site, or the account Keycloak confirmed; empty if unknown.
    """
    details = {"method": method}
    if reason:
        details["reason"] = reason
    organization_id = user.organization_id if user is not None else None
    return record(Action.LOGIN_FAILED, organization_id=organization_id, actor=email, details=details)


# --- Users and roles ---


def record_organization_registered(user):
    return record(
        Action.ORGANIZATION_REGISTERED,
        organization_id=user.organization_id,
        actor=user.email,
        details={"roles": roles_of(user)},
    )


def record_invitation_sent(actor, invitation):
    return record(
        Action.INVITATION_SENT,
        organization_id=invitation.organization_id,
        actor=actor_email(actor),
        target=invitation.email,
        details={"roles": roles_of(invitation)},
    )


def record_member_joined(user):
    return record(
        Action.MEMBER_JOINED, organization_id=user.organization_id, actor=user.email, details={"roles": roles_of(user)}
    )


def record_member_update(actor, before, member):
    """Compare `before` (member_state) with the saved member and record what changed; nothing if nothing did.

    Deactivating and reactivating get their own action; any other change of roles, name or organization is
    "member changed", with the roles before and after. The name itself is not stored, only that it changed.
    """
    after = member_state(member)
    organization_id = member.organization_id or before["organization_id"]
    if before["is_active"] != after["is_active"]:
        action = Action.MEMBER_REACTIVATED if after["is_active"] else Action.MEMBER_DEACTIVATED
        return record(action, organization_id=organization_id, actor=actor_email(actor), target=member.email)
    details = {}
    if before["roles"] != after["roles"]:
        details["rolesBefore"], details["rolesAfter"] = before["roles"], after["roles"]
    if before["name"] != after["name"]:
        details["nameChanged"] = True
    if before["organization_id"] != after["organization_id"]:
        details["organizationChanged"] = True
    if not details:
        return None
    return record(
        Action.MEMBER_CHANGED,
        organization_id=organization_id,
        actor=actor_email(actor),
        target=member.email,
        details=details,
    )


def record_member_deleted(actor, member):
    return record(
        Action.MEMBER_DELETED,
        organization_id=member.organization_id,
        actor=actor_email(actor),
        target=member.email,
        details={"roles": roles_of(member)},
    )


# --- API tokens ---


def record_token_created(actor, token):
    return record(
        Action.TOKEN_CREATED,
        organization_id=token.user.organization_id,
        actor=actor_email(actor),
        target=token_label(token),
        details={"owner": token.user.email},
    )


def record_token_revoked(actor, token):
    return record(
        Action.TOKEN_REVOKED,
        organization_id=token.user.organization_id,
        actor=actor_email(actor),
        target=token_label(token),
        details={"owner": token.user.email},
    )


# --- API requests ---


def record_api_request(request, response, token=None):
    """One entry per API call, also for rejected ones (401, 403, 400, 429 …).

    `token` is the token the call sent, if it matches one, even a revoked or expired one: the entry then goes to the
    token owner's organization, so the Org Admin sees calls with old tokens too. Only the method, the path without
    its query string and the status are stored, never the body or the Authorization header (REQ-SEC-007).
    """
    user = getattr(request, "user", None)
    if token is not None:
        owner, auth = token.user, "token"
    elif user is not None and user.is_authenticated:
        owner, auth = user, "session"
    else:
        owner, auth = None, "none"
    details = {"method": request.method, "path": request.path[:200], "status": response.status_code, "auth": auth}
    return record(
        Action.API_REQUEST,
        organization_id=owner.organization_id if owner else None,
        actor=owner.email if owner else "",
        target=token_label(token) if token is not None else "",
        details=details,
    )


# --- Deletions ---


def record_checks_deleted(actor, organization, count, received_from, received_to):
    """Deleted check requests: how many and the date range only, never their content (REQ-FUNC-061, C-09).

    For the deletion of old checks (SCRUM-103); the dates are the first and last received_at of what was deleted.
    """
    details = {"count": count, "from": received_from.isoformat(), "to": received_to.isoformat()}
    return record(Action.CHECKS_DELETED, organization_id=organization.pk, actor=actor_email(actor), details=details)


# --- Reading ---


def role_list(roles):
    return ", ".join(roles) if roles else _("no role")


def describe(entry):
    """The entry as one translated sentence for the audit log page."""
    d = entry.details
    match entry.action:
        case Action.LOGIN_SUCCEEDED:
            return _("Logged in with Keycloak") if d.get("method") == "keycloak" else _("Logged in on the admin site")
        case Action.LOGIN_FAILED:
            text = (
                _("Login with Keycloak failed")
                if d.get("method") == "keycloak"
                else _("Login on the admin site failed")
            )
            if d.get("reason") == "inactive":
                text += " – " + _("account or organization deactivated")
            return text
        case Action.ORGANIZATION_REGISTERED:
            return _("Registered the organization and got the roles %(roles)s") % {"roles": role_list(d["roles"])}
        case Action.INVITATION_SENT:
            return _("Invited %(email)s as %(roles)s") % {"email": entry.target, "roles": role_list(d["roles"])}
        case Action.MEMBER_JOINED:
            return _("Joined the organization as %(roles)s") % {"roles": role_list(d["roles"])}
        case Action.MEMBER_CHANGED:
            parts = []
            if "rolesBefore" in d:
                parts.append(
                    _("roles %(before)s → %(after)s")
                    % {"before": role_list(d["rolesBefore"]), "after": role_list(d["rolesAfter"])}
                )
            if d.get("nameChanged"):
                parts.append(_("name changed"))
            if d.get("organizationChanged"):
                parts.append(_("moved to another organization"))
            return _("Changed %(email)s: %(changes)s") % {"email": entry.target, "changes": "; ".join(parts)}
        case Action.MEMBER_DEACTIVATED:
            return _("Deactivated %(email)s") % {"email": entry.target}
        case Action.MEMBER_REACTIVATED:
            return _("Reactivated %(email)s") % {"email": entry.target}
        case Action.MEMBER_DELETED:
            return _("Deleted %(email)s") % {"email": entry.target}
        case Action.TOKEN_CREATED:
            return _("Created API token %(token)s for %(owner)s") % {"token": entry.target, "owner": d["owner"]}
        case Action.TOKEN_REVOKED:
            return _("Revoked API token %(token)s of %(owner)s") % {"token": entry.target, "owner": d["owner"]}
        case Action.API_REQUEST:
            call = f"{d['method']} {d['path']} → {d['status']}"
            if d.get("auth") == "token":
                return _("%(call)s with API token %(token)s") % {"call": call, "token": entry.target}
            if d.get("auth") == "session":
                return _("%(call)s with a web session") % {"call": call}
            return _("%(call)s without login") % {"call": call}
        case Action.CHECKS_DELETED:
            return ngettext(
                "Deleted %(count)s check received from %(start)s to %(end)s",
                "Deleted %(count)s checks received from %(start)s to %(end)s",
                d["count"],
            ) % {
                "count": d["count"],
                "start": d["from"][:10],
                "end": d["to"][:10],
            }
    return entry.get_action_display()
