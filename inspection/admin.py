from django.contrib import admin

from core.admin import FrozenOneToOneMixin
from inspection.models import (
    Inspection,
    InspectionResult,
    LeagueInspection,
    Photo,
    Robot,
)


@admin.register(LeagueInspection)
class LeagueInspectionAdmin(FrozenOneToOneMixin, admin.ModelAdmin):
    frozen_field = "league"
    list_display = ("league", "robots_per_team", "on_missing", "created_at")
    list_filter = ("league__tournament",)
    list_select_related = ("league__tournament",)


@admin.register(Robot)
class RobotAdmin(admin.ModelAdmin):  # no longer the only place: see the inspection pages
    list_display = ("team", "number", "name", "created_at")
    list_filter = ("team__league__tournament",)
    list_select_related = ("team",)
    search_fields = ("team__name", "name")


class ViewOnlyAdmin(admin.ModelAdmin):
    """Recorded inspections are never changed afterwards: view only, no add or change, and
    deleted only with the robot, team or match they belong to."""

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        """Only with what it belongs to: deleting a robot, team or match in its own admin asks
        each related record's admin; never this admin's own delete button, action or URL."""
        match = getattr(request, "resolver_match", None)
        if obj is None or match is None or match.namespace != self.admin_site.name:
            return False
        if (match.url_name or "").startswith(f"{self.opts.app_label}_{self.opts.model_name}_"):
            return False
        return super().has_delete_permission(request, obj)


@admin.register(Inspection)
class InspectionAdmin(ViewOnlyAdmin):
    list_display = ("robot", "inspection_date", "result", "inspected_by")
    list_filter = ("result", "robot__team__league__tournament")
    list_select_related = ("robot__team", "inspected_by")
    date_hierarchy = "inspection_date"


@admin.register(InspectionResult)
class InspectionResultAdmin(ViewOnlyAdmin):
    list_display = (
        "inspection",
        "criterion_key",
        "value_number",
        "value_bool",
        "value_choice",
        "passed",
    )
    list_filter = ("passed", "criterion_key")
    list_select_related = ("inspection__robot__team",)


@admin.register(Photo)
class PhotoAdmin(admin.ModelAdmin):
    list_display = ("robot", "team", "caption", "inspection", "uploaded_by", "created_at")
    list_select_related = ("robot__team", "team", "inspection", "uploaded_by")
