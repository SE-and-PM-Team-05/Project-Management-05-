from django.contrib import admin, messages
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from django.db.models import Count
from django.utils.text import capfirst

from audit import log as audit

from .models import Organization, User


@admin.register(User)
class UserAdmin(BaseUserAdmin):
    ordering = ["email"]
    list_display = ["email", "organization", "first_name", "last_name", "is_active", "is_superuser"]
    search_fields = ["email", "first_name", "last_name"]
    fieldsets = [
        (None, {"fields": ["email", "password", "must_change_password"]}),
        ("Personal info", {"fields": ["first_name", "last_name"]}),
        ("Organization", {"fields": ["organization", "is_org_admin", "is_request_user", "is_review_user"]}),
        ("Permissions", {"fields": ["is_active", "is_staff", "is_superuser", "groups", "user_permissions"]}),
        ("Important dates", {"fields": ["last_login", "date_joined"]}),
    ]
    add_fieldsets = [(None, {"classes": ["wide"], "fields": ["email", "password1", "password2"]})]

    # Role and user changes made here show up in the organization's audit log too (REQ-FUNC-061).
    def save_model(self, request, obj, form, change):
        before = audit.member_state(User.objects.get(pk=obj.pk)) if change else None
        super().save_model(request, obj, form, change)
        if before is not None:
            audit.record_member_update(request.user, before, obj)

    def delete_model(self, request, obj):
        audit.record_member_deleted(request.user, obj)
        super().delete_model(request, obj)

    def delete_queryset(self, request, queryset):
        for user in queryset:
            audit.record_member_deleted(request.user, user)
        super().delete_queryset(request, queryset)


@admin.register(Organization)
class OrganizationAdmin(admin.ModelAdmin):
    """The Super Admin's organization screen (REQ-FUNC-014).

    Shows how many checks an organization has stored, never what they contain (REQ-FUNC-063): there is no admin
    for check requests, and the delete page lists counts instead of the records it deletes.
    """

    list_display = ["name", "created_at", "number_of_checks", "is_active", "vat_number", "vat_verified", "is_verified"]
    # "Empty" = VAT unverified: VIES could not verify the number at registration (REQ-FUNC-004).
    list_filter = ["is_active", ("vat_verified_at", admin.EmptyFieldListFilter)]
    search_fields = ["name", "vat_number"]
    actions = ["deactivate", "reactivate"]

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(number_of_checks=Count("check_requests"))

    @admin.display(description="Number of checks", ordering="number_of_checks")
    def number_of_checks(self, organization):
        return organization.number_of_checks

    @admin.display(boolean=True, description="VAT verified", ordering="vat_verified_at")
    def vat_verified(self, organization):
        return not organization.vat_unverified

    @admin.action(description="Deactivate selected organizations")
    def deactivate(self, request, queryset):
        count = queryset.update(is_active=False)
        self.message_user(request, f"{count} organization(s) deactivated: their users and API tokens are rejected.")

    @admin.action(description="Reactivate selected organizations")
    def reactivate(self, request, queryset):
        count = queryset.update(is_active=True)
        self.message_user(request, f"{count} organization(s) reactivated.", messages.SUCCESS)

    def get_deleted_objects(self, objs, request):
        """The delete page lists the organizations and how many records of each kind go with them.

        Django's own list names every record, which for a check request is the partner's VAT number and the date
        it was checked: content the Super Admin must not see (REQ-FUNC-063). Deleting an organization deletes its
        users, their API tokens, its invitations and its check requests with their results (REQ-FUNC-014).
        """
        deleted, model_count, perms_needed, protected = super().get_deleted_objects(objs, request)
        summary = [str(organization) for organization in objs]
        summary += [f"{capfirst(name)}: {count}" for name, count in model_count.items() if str(name) != "organizations"]
        return summary, model_count, perms_needed, protected
