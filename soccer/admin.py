from django import forms
from django.contrib import admin
from django.db import models

from core.models import TournamentMembership
from soccer.assignments import scheduled_assignments_against
from soccer.models import (
    AwardScore,
    FieldAvailability,
    Inspection,
    InspectionMeasurement,
    LeagueInspectionProfile,
    LeagueScheduleOverrides,
    Match,
    MatchReferee,
    Module,
    Referee,
    RefereeAvailability,
    RefereeLeagueEligibility,
    RefereeTeamConflict,
    Robot,
    RobotPhoto,
    ScheduleTemplate,
    SoccerStageConfig,
)


class FrozenOneToOneMixin:
    """Read-only OneToOne target on change: moving it collides with or strands a config row."""

    frozen_field = ""

    def get_readonly_fields(self, request, obj=None):
        readonly = tuple(super().get_readonly_fields(request, obj))
        if obj is None or self.frozen_field in readonly:
            return readonly
        return (*readonly, self.frozen_field)


class HostOnlyFieldMixin:
    """Show `host_only_field` only to superusers and hosts of the row's tournament.

    The add form has no tournament yet, so any host membership shows the field and
    `save_model` re-checks the resolved tournament. On change the field is absent
    from the form, so the stored value survives untouched.
    """

    host_only_field = ""

    def tournament_id_of(self, obj):
        return obj.tournament_id

    def _user_can_see(self, request, obj):
        user = request.user
        if user.is_superuser:
            return True
        qs = TournamentMembership.objects.filter(user=user, role=TournamentMembership.Role.HOST)
        if obj is not None:
            tournament_id = self.tournament_id_of(obj)
            if tournament_id is None:
                return False
            qs = qs.filter(tournament_id=tournament_id)
        return qs.exists()

    def get_fields(self, request, obj=None):
        fields = list(super().get_fields(request, obj))
        if self._user_can_see(request, obj):
            return fields
        return [f for f in fields if f != self.host_only_field]

    def save_model(self, request, obj, form, change):
        if not change and not self._user_can_see(request, obj):
            setattr(obj, self.host_only_field, "")
        super().save_model(request, obj, form, change)


class MatchRefereeInline(admin.TabularInline):
    model = MatchReferee
    extra = 0
    autocomplete_fields = ("referee",)
    fields = ("referee", "role", "assigned_at")
    readonly_fields = ("assigned_at",)


@admin.register(SoccerStageConfig)
class SoccerStageConfigAdmin(FrozenOneToOneMixin, admin.ModelAdmin):
    frozen_field = "stage"
    list_display = (
        "stage",
        "rr_legs",
        "swiss_rounds",
        "auto_pair_next_round",
        "se_bracket_size",
        "knockout_format",
        "third_place_match",
        "takes_from_place",
        "takes_to_place",
        "referees_per_match",
        "referees_per_match_max",
        "seed_source_stage",
    )
    list_filter = ("stage__league__tournament",)
    list_select_related = ("stage__league__tournament", "seed_source_stage__league")
    search_fields = ("stage__name", "stage__league__name")
    autocomplete_fields = ("stage", "seed_source_stage")
    readonly_fields = ("auto_seeded_at",)


@admin.register(FieldAvailability)
class FieldAvailabilityAdmin(admin.ModelAdmin):
    list_display = ("field", "date", "starts_at", "ends_at")
    list_filter = ("field__tournament", "field")
    list_select_related = ("field__tournament",)
    search_fields = ("field__name", "field__short_name")
    autocomplete_fields = ("field",)
    readonly_fields = ("created_at",)


@admin.register(Match)
class MatchAdmin(admin.ModelAdmin):
    list_display = (
        "code",
        "stage",
        "sequence",
        "home_team",
        "away_team",
        "status",
        "home_goals",
        "away_goals",
        "scheduled_start",
        "field",
        "version",
    )
    list_filter = ("status", "is_bye", "stage__league__tournament", "field")
    list_select_related = ("stage__league__tournament", "home_team", "away_team", "field")
    search_fields = ("code", "home_team__name", "away_team__name")
    autocomplete_fields = ("stage", "home_team", "away_team", "field", "reported_by")
    # The confirmation flags are set only by the referee-app result API.
    readonly_fields = (
        "code",
        "version",
        "created_at",
        "updated_at",
        "home_confirmed",
        "away_confirmed",
    )
    inlines = (MatchRefereeInline,)


@admin.register(Referee)
class RefereeAdmin(HostOnlyFieldMixin, admin.ModelAdmin):
    host_only_field = "notes"
    list_display = ("last_name", "first_name", "tournament", "experience_level", "active")
    list_filter = ("tournament", "active")
    list_select_related = ("tournament",)
    search_fields = ("last_name", "first_name")  # never `notes`: host-only
    autocomplete_fields = ("tournament",)
    readonly_fields = ("created_at",)
    ordering = (
        models.F("experience_level").desc(nulls_last=True),
        "last_name",
        "first_name",
        "id",
    )


@admin.register(RefereeAvailability)
class RefereeAvailabilityAdmin(admin.ModelAdmin):
    list_display = ("referee", "starts_at", "ends_at")
    list_filter = ("referee__tournament",)
    list_select_related = ("referee__tournament",)
    search_fields = ("referee__last_name", "referee__first_name")
    autocomplete_fields = ("referee",)
    readonly_fields = ("created_at",)


@admin.register(RefereeLeagueEligibility)
class RefereeLeagueEligibilityAdmin(admin.ModelAdmin):
    list_display = ("referee", "league")
    list_filter = ("league__tournament", "league")
    list_select_related = ("referee", "league__tournament")
    search_fields = ("referee__last_name", "referee__first_name", "league__name")
    autocomplete_fields = ("referee", "league")
    readonly_fields = ("created_at",)


class RefereeTeamConflictAdminForm(forms.ModelForm):
    """Refuse a new conflict with a team of an upcoming match the referee is assigned to.

    The app and the CSV import unassign those matches after a confirmation; admin is a
    superuser break-glass, so it names the matches and leaves the unassigning to the app.
    """

    class Meta:
        model = RefereeTeamConflict
        fields = ("referee", "team", "reason")

    def clean(self):
        cleaned = super().clean()
        referee, team = cleaned.get("referee"), cleaned.get("team")
        if referee is None or team is None:
            return cleaned
        if self.instance.pk and (self.instance.referee_id, self.instance.team_id) == (
            referee.pk,
            team.pk,
        ):
            return cleaned  # an existing conflict (reason edit): nothing new
        matches = scheduled_assignments_against(referee, {team.pk})
        if matches:
            codes = ", ".join(match.code for match in matches)
            raise forms.ValidationError(
                f"{referee.first_name} {referee.last_name} is still assigned to {codes} with "
                f"{team.name}. Unassign those matches first (or add the conflict on the "
                "referee page, which offers to unassign them)."
            )
        return cleaned


@admin.register(RefereeTeamConflict)
class RefereeTeamConflictAdmin(HostOnlyFieldMixin, admin.ModelAdmin):
    form = RefereeTeamConflictAdminForm
    host_only_field = "reason"  # may carry relationship PII: never listed/searched
    list_display = ("referee", "team")
    list_filter = ("team__league__tournament",)
    list_select_related = ("referee", "team__league__tournament")
    search_fields = ("referee__last_name", "referee__first_name", "team__name")
    autocomplete_fields = ("referee", "team")
    readonly_fields = ("created_at",)

    def tournament_id_of(self, obj):
        return None if obj.team_id is None else obj.team.league.tournament_id


@admin.register(MatchReferee)
class MatchRefereeAdmin(admin.ModelAdmin):
    list_display = ("match", "referee", "role", "pinned", "assigned_at")
    list_filter = ("role", "match__stage__league__tournament", "match__stage")
    list_select_related = ("match__stage__league__tournament", "referee")
    search_fields = ("match__code", "referee__last_name", "referee__first_name")
    autocomplete_fields = ("match", "referee")
    readonly_fields = ("assigned_at",)


@admin.register(ScheduleTemplate)
class ScheduleTemplateAdmin(FrozenOneToOneMixin, admin.ModelAdmin):
    frozen_field = "tournament"
    list_display = (
        "tournament",
        "default_match_duration",
        "default_period_duration",
        "default_half_time_duration",
        "referees_per_match",
        "referees_per_match_max",
        "conflict_rule_recorded",
        "conflict_rule_organization",
        "conflict_rule_region",
        "autoplace_enabled",
    )
    list_filter = ("autoplace_enabled",)
    list_select_related = ("tournament",)
    search_fields = ("tournament__name",)
    autocomplete_fields = ("tournament",)


@admin.register(LeagueScheduleOverrides)
class LeagueScheduleOverridesAdmin(FrozenOneToOneMixin, admin.ModelAdmin):
    frozen_field = "league"
    list_display = ("league", "match_duration")
    list_select_related = ("league__tournament",)
    search_fields = ("league__name", "league__tournament__name")
    autocomplete_fields = ("league",)


@admin.register(LeagueInspectionProfile)
class LeagueInspectionProfileAdmin(FrozenOneToOneMixin, admin.ModelAdmin):
    frozen_field = "league"
    list_display = ("league", "robots_per_team", "created_at")
    list_filter = ("league__tournament",)
    list_select_related = ("league__tournament",)


@admin.register(Robot)
class RobotAdmin(admin.ModelAdmin):  # no longer the only place: see the inspection pages
    list_display = ("team", "number", "name", "created_at")
    list_filter = ("team__league__tournament",)
    list_select_related = ("team",)
    search_fields = ("team__name", "name")


@admin.register(Module)
class ModuleAdmin(admin.ModelAdmin):
    list_display = ("mac_address", "label", "tournament", "robot")
    list_filter = ("tournament",)
    list_select_related = ("tournament", "robot__team")
    search_fields = ("mac_address", "label")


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


@admin.register(InspectionMeasurement)
class InspectionMeasurementAdmin(ViewOnlyAdmin):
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


@admin.register(RobotPhoto)
class RobotPhotoAdmin(admin.ModelAdmin):
    list_display = ("robot", "caption", "inspection", "uploaded_by", "created_at")
    list_select_related = ("robot__team", "inspection", "uploaded_by")


@admin.register(AwardScore)
class AwardScoreAdmin(admin.ModelAdmin):
    """Hand-entered interview, sportsmanship and community scores (the award scores page is the
    normal way in; this is for site admins)."""

    list_display = ("team", "criterion", "points")
    list_filter = ("criterion", "team__league__tournament")
    list_select_related = ("team__league__tournament",)
    search_fields = ("team__name",)
    autocomplete_fields = ("team",)
