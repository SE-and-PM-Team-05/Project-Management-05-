import hashlib
import secrets

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.mail import send_mail
from django.db import transaction
from django.http import HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import get_language
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST
from mozilla_django_oidc.views import OIDCAuthenticationRequestView

from audit import log as audit

from .forms import InvitationForm, MemberEditForm, RegistrationForm
from .models import Invitation, User

PROTECTED_ROLES = [
    ("is_org_admin", "Org Admin"),
    ("is_review_user", "Review User"),
]


class KeycloakLoginView(OIDCAuthenticationRequestView):
    """Open Keycloak's login and sign-up pages in the app's language; Keycloak keeps it for its emails (REQ-INT-001)."""

    def get_extra_params(self, request):
        return {**super().get_extra_params(request), "ui_locales": get_language()}


def last_active_role(member, roles_removed):
    """Return a protected role if removing it leaves no other active users."""
    for role_field, role_name in PROTECTED_ROLES:
        if member.is_active and role_field in roles_removed and getattr(member, role_field):
            remaining = User.objects.filter(
                organization=member.organization,
                is_active=True,
                **{role_field: True},
            ).exclude(pk=member.pk)

            if not remaining.exists():
                return role_name

    return None


@login_required
def register(request):
    if request.user.organization_id or request.user.is_superuser:
        return redirect("home")

    form = RegistrationForm(request.POST or None)

    if request.method == "POST" and form.is_valid():
        organization = form.save(request.user)
        if organization:
            request.user.refresh_from_db()
            audit.record_organization_registered(request.user)
        if organization and organization.vat_unverified:
            messages.warning(
                request,
                _(
                    "Your organization is registered, but VIES, the EU's VAT number register, could not be reached to "
                    "verify your VAT number. It is marked “VAT unverified” for now."
                ),
            )
        return redirect("team_members")

    return render(request, "accounts/register.html", {"form": form})


@login_required
def team_members(request):
    if not request.user.is_org_admin or request.user.organization is None:
        return HttpResponseForbidden(_("Only Organization Admins can manage team members."))

    members = User.objects.filter(organization=request.user.organization).order_by("first_name", "last_name")

    return render(
        request,
        "accounts/team_members.html",
        {"members": members},
    )


@login_required
@transaction.atomic
def invite_member(request):
    if not request.user.is_org_admin or request.user.organization is None:
        return HttpResponseForbidden(_("Only Organization Admins can invite team members."))

    form = InvitationForm(request.POST or None)

    if request.method == "POST" and form.is_valid():
        email = form.cleaned_data["email"].strip()

        # Someone who logged in through Keycloak but hasn't joined an organization yet can still be invited.
        if User.objects.filter(email__iexact=email).exclude(organization=None, is_superuser=False).exists():
            form.add_error(
                "email",
                _(
                    "This email address already belongs to an account in an organization, so it can't be invited. "
                    "Use another email address."
                ),
            )

        elif Invitation.objects.filter(
            organization=request.user.organization,
            email__iexact=email,
            accepted_at__isnull=True,
            revoked_at__isnull=True,
            expires_at__gt=timezone.now(),
        ).exists():
            form.add_error(
                "email",
                _("A pending invitation already exists for this email address."),
            )

        else:
            token = secrets.token_urlsafe(32)
            token_hash = hashlib.sha256(token.encode()).hexdigest()

            invitation = Invitation.objects.create(
                organization=request.user.organization,
                email=email,
                token_hash=token_hash,
                is_org_admin=form.cleaned_data["is_org_admin"],
                is_request_user=form.cleaned_data["is_request_user"],
                is_review_user=form.cleaned_data["is_review_user"],
            )

            invitation_url = request.build_absolute_uri(reverse("accept_invitation", args=[token]))

            send_mail(
                subject=_("Invitation to BizPartnerCheck"),
                message=_(
                    "You have been invited to join %(organization)s on BizPartnerCheck.\n\n"
                    "Accept your invitation here:\n%(url)s\n\n"
                    "This invitation expires in 7 days."
                )
                % {"organization": invitation.organization.name, "url": invitation_url},
                from_email=None,
                recipient_list=[email],
                fail_silently=False,
            )
            audit.record_invitation_sent(request.user, invitation)

            return redirect("team_members")

    return render(
        request,
        "accounts/invite_member.html",
        {"form": form},
    )


@login_required
def accept_invitation(request, token):
    """Join the inviting organization with the account the invitee logged in with (REQ-FUNC-004)."""
    token_hash = hashlib.sha256(token.encode()).hexdigest()

    with transaction.atomic():
        # Locked so two invitations accepted at the same time can't move the user between organizations.
        user = User.objects.select_for_update().get(pk=request.user.pk)
        invitation = (
            Invitation.objects.select_for_update().select_related("organization").filter(token_hash=token_hash).first()
        )

        if invitation is None or not invitation.is_valid():
            return render(request, "accounts/invitation_invalid.html", status=400)

        if user.email.lower() != invitation.email.lower() or user.organization_id or user.is_superuser:
            return render(
                request,
                "accounts/invitation_invalid.html",
                {"wrong_account": True, "invited_email": invitation.email},
                status=403,
            )

        if request.method == "POST":
            user.organization = invitation.organization
            user.is_org_admin = invitation.is_org_admin
            user.is_request_user = invitation.is_request_user
            user.is_review_user = invitation.is_review_user
            user.save(update_fields=["organization", "is_org_admin", "is_request_user", "is_review_user"])

            invitation.accepted_at = timezone.now()
            invitation.save(update_fields=["accepted_at"])
            audit.record_member_joined(user)

            return render(request, "accounts/invitation_accepted.html")

    return render(request, "accounts/accept_invitation.html", {"invitation": invitation})


@login_required
@transaction.atomic
def edit_member(request, member_id):
    if not request.user.is_org_admin or request.user.organization is None:
        return HttpResponseForbidden(_("Only Organization Admins can edit team members."))

    member = get_object_or_404(
        User.objects.select_for_update(),
        pk=member_id,
        organization=request.user.organization,
    )

    initial_data = {
        "first_name": member.first_name,
        "last_name": member.last_name,
        "is_org_admin": member.is_org_admin,
        "is_request_user": member.is_request_user,
        "is_review_user": member.is_review_user,
    }

    form = MemberEditForm(request.POST or None, initial=initial_data)

    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data

        roles_removed = {role_field for role_field, _ in PROTECTED_ROLES if not data[role_field]}

        role_name = last_active_role(member, roles_removed)

        if role_name:
            messages.error(
                request,
                _("You cannot remove the last active %(role)s.") % {"role": role_name},
            )
            return redirect("team_members")

        before = audit.member_state(member)
        member.first_name = data["first_name"]
        member.last_name = data["last_name"]
        member.is_org_admin = data["is_org_admin"]
        member.is_request_user = data["is_request_user"]
        member.is_review_user = data["is_review_user"]

        member.save()
        audit.record_member_update(request.user, before, member)

        return redirect("team_members")

    return render(
        request,
        "accounts/edit_member.html",
        {"form": form, "member": member},
    )


@login_required
@require_POST
@transaction.atomic
def deactivate_member(request, member_id):
    if not request.user.is_org_admin or request.user.organization is None:
        return HttpResponseForbidden(_("Only Organization Admins can deactivate team members."))

    member = get_object_or_404(
        User.objects.select_for_update(),
        pk=member_id,
        organization=request.user.organization,
    )

    roles_removed = {role_field for role_field, _ in PROTECTED_ROLES}

    role_name = last_active_role(member, roles_removed)

    if role_name:
        messages.error(
            request,
            _("You cannot deactivate the last active %(role)s.") % {"role": role_name},
        )
        return redirect("team_members")

    if member.is_active:
        before = audit.member_state(member)
        member.is_active = False
        member.save(update_fields=["is_active"])
        audit.record_member_update(request.user, before, member)

    return redirect("team_members")


@login_required
@require_POST
@transaction.atomic
def reactivate_member(request, member_id):
    if not request.user.is_org_admin or request.user.organization is None:
        return HttpResponseForbidden(_("Only Organization Admins can reactivate team members."))

    member = get_object_or_404(
        User.objects.select_for_update(),
        pk=member_id,
        organization=request.user.organization,
    )

    before = audit.member_state(member)
    member.is_active = True
    member.save(update_fields=["is_active"])
    audit.record_member_update(request.user, before, member)

    return redirect("team_members")


@login_required
@require_POST
@transaction.atomic
def delete_member(request, member_id):
    if not request.user.is_org_admin or request.user.organization is None:
        return HttpResponseForbidden(_("Only Organization Admins can delete team members."))

    member = get_object_or_404(
        User.objects.select_for_update(),
        pk=member_id,
        organization=request.user.organization,
    )

    roles_removed = {role_field for role_field, _ in PROTECTED_ROLES}

    role_name = last_active_role(member, roles_removed)

    if role_name:
        messages.error(
            request,
            _("You cannot delete the last active %(role)s.") % {"role": role_name},
        )
        return redirect("team_members")

    audit.record_member_deleted(request.user, member)
    member.delete()

    return redirect("team_members")
