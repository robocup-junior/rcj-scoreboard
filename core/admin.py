from django.contrib import admin
from django.contrib.auth import get_user_model
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin

from core.models import Region, RegionAdmin

User = get_user_model()

# Re-register User with search_fields so autocomplete_fields works on
# FKs that point at User (e.g. RegionAdminModelAdmin below).
admin.site.register(User, BaseUserAdmin)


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
