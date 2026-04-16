from django.contrib import admin
from django.contrib.auth import get_user_model
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from django.contrib.auth.forms import AdminUserCreationForm, UserChangeForm

from core.models import Region, RegionAdmin

User = get_user_model()


class EmailUserCreationForm(AdminUserCreationForm):
    """Add form that requires email (our USERNAME_FIELD) instead of username."""

    class Meta(AdminUserCreationForm.Meta):
        model = User
        fields = ("email",)


class EmailUserChangeForm(UserChangeForm):
    class Meta(UserChangeForm.Meta):
        model = User


@admin.register(User)
class UserModelAdmin(BaseUserAdmin):
    """User admin adapted for email-as-username model."""

    form = EmailUserChangeForm
    add_form = EmailUserCreationForm
    ordering = ("email",)
    list_display = ("email", "first_name", "last_name", "is_staff")
    search_fields = ("email", "first_name", "last_name")
    add_fieldsets = (
        (
            None,
            {
                "classes": ("wide",),
                "fields": ("email", "usable_password", "password1", "password2"),
            },
        ),
    )


@admin.register(Region)
class RegionModelAdmin(admin.ModelAdmin):
    list_display = ("name", "slug", "country_list", "created_at")
    search_fields = ("name", "slug")
    prepopulated_fields = {"slug": ("name",)}
    readonly_fields = ("created_at",)

    @admin.display(description="Countries")
    def country_list(self, obj):
        codes = obj.country_codes
        if not codes:
            return "\u2014"
        return ", ".join(str(c) for c in codes)


@admin.register(RegionAdmin)
class RegionAdminModelAdmin(admin.ModelAdmin):
    list_display = ("user", "region", "granted_at")
    list_filter = ("region",)
    search_fields = ("user__email", "region__name")
    autocomplete_fields = ("user", "region")
    readonly_fields = ("granted_at",)
