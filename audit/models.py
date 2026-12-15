"""The audit log: who did what in an organization, and when (REQ-FUNC-061, REQ-FUNC-062, REQ-SEC-007, SCRUM-34).

One AuditEntry per audited action. Entries are never changed (checks.models.ImmutableModel); they go only with
their organization, when the Super Admin deletes it. The actor is kept as an email address, not as a foreign key,
so an entry still says who acted after that user is deleted.

Entries never hold passwords, token values, request bodies, query strings or check request content (REQ-SEC-007):
audit/log.py is the only place that writes them and decides what goes into `target` and `details`.
"""

from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from accounts.models import Organization
from checks.models import ImmutableModel


class AuditEntry(ImmutableModel):
    class Action(models.TextChoices):
        # The values are stable, language-neutral codes; only the labels are translated (REQ-FUNC-049).
        LOGIN_SUCCEEDED = "login_succeeded", _("Successful login")
        LOGIN_FAILED = "login_failed", _("Failed login")
        ORGANIZATION_REGISTERED = "organization_registered", _("Organization registered")
        INVITATION_SENT = "invitation_sent", _("Invitation sent")
        MEMBER_JOINED = "member_joined", _("Member joined")
        MEMBER_CHANGED = "member_changed", _("Member changed")
        MEMBER_DEACTIVATED = "member_deactivated", _("Member deactivated")
        MEMBER_REACTIVATED = "member_reactivated", _("Member reactivated")
        MEMBER_DELETED = "member_deleted", _("Member deleted")
        TOKEN_CREATED = "token_created", _("API token created")
        TOKEN_REVOKED = "token_revoked", _("API token revoked")
        API_REQUEST = "api_request", _("API request")
        CHECKS_DELETED = "checks_deleted", _("Checks deleted")

    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    # Empty for actions that belong to no organization: the Super Admin's logins, a failed login or an API call
    # that matches no account. Org Admins never see those (REQ-FUNC-062).
    organization = models.ForeignKey(
        Organization, on_delete=models.CASCADE, null=True, blank=True, related_name="audit_entries"
    )
    actor_email = models.CharField(
        max_length=254, blank=True, help_text="Who acted; empty when nobody could be identified."
    )
    action = models.CharField(max_length=40, choices=Action.choices)
    target = models.CharField(
        max_length=300, blank=True, help_text="What the action was done to, e.g. a member's email or a token's name."
    )
    details = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [models.Index(fields=["organization", "-created_at"], name="audit_org_created_idx")]
        verbose_name_plural = "audit entries"

    def __str__(self):
        return f"{self.created_at:%Y-%m-%d %H:%M:%S} {self.actor_email or '-'} {self.action}"
