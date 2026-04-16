from django.contrib import admin

from core.models import Region, RegionAdmin


@admin.register(Region)
class RegionModelAdmin(admin.ModelAdmin):
    list_display = ("name", "slug", "country_codes", "created_at")
    search_fields = ("name", "slug")
    prepopulated_fields = {"slug": ("name",)}  # noqa: RUF012


@admin.register(RegionAdmin)
class RegionAdminModelAdmin(admin.ModelAdmin):
    list_display = ("user", "region", "granted_at")
    list_filter = ("region",)
    search_fields = ("user__email", "region__name")
    raw_id_fields = ("user",)
    autocomplete_fields = ("region",)
