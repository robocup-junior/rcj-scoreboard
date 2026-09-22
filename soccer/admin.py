from django.contrib import admin
from django.db import models

from core.models import TournamentMembership
from soccer.models import (
    Inspection,
    InspectionMeasurement,
    LeagueInspectionProfile,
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
    VenueAvailability,
)


class FrozenOneToOneMixin:
    """Make `frozen_field` (a OneToOne target) read-only on the change form:
    moving it would collide with the other row's config or strand the old one."""

    frozen_field = ""

    def get_readonly_fields(self, request, obj=None):
        base = list(super().get_readonly_fields(request, obj))
        if obj is not None and self.frozen_field not in base:
            base.append(self.frozen_field)
        return tuple(base)


class HostOnlyFieldMixin:
    """Gate a free-text field (`host_only_field`) to superusers and hosts of the
    row's tournament. On the add form no tournament is bound yet, so any host
    membership shows the field and `save_model` re-checks against the resolved
    tournament and blanks it. On change the field was stripped from the form, so
    the DB value passes through untouched."""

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
        if not self._user_can_see(request, obj):
            fields = [f for f in fields if f != self.host_only_field]
        return fields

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
        "se_bracket_size",
        "num_qualifiers",
        "seed_source_stage",
    )
    list_filter = ("stage__league__tournament",)
    list_select_related = (
        "stage",
        "stage__league",
        "stage__league__tournament",
        "seed_source_stage",
        "seed_source_stage__league",
    )
    search_fields = ("stage__name", "stage__league__name")
    autocomplete_fields = ("stage", "seed_source_stage")
    readonly_fields = ("auto_seeded_at",)


@admin.register(VenueAvailability)
class VenueAvailabilityAdmin(admin.ModelAdmin):
    list_display = ("venue", "date", "starts_at", "ends_at")
    list_filter = ("venue__tournament", "venue")
    list_select_related = ("venue", "venue__tournament")
    search_fields = ("venue__name", "venue__short_name")
    autocomplete_fields = ("venue",)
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
        "venue",
        "version",
    )
    list_filter = ("status", "is_bye", "stage__league__tournament", "venue")
    list_select_related = (
        "stage",
        "stage__league",
        "stage__league__tournament",
        "home_team",
        "away_team",
        "venue",
    )
    search_fields = ("code", "home_team__name", "away_team__name")
    autocomplete_fields = ("stage", "home_team", "away_team", "venue", "reported_by")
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
    list_display = ("last_name", "first_name", "tournament", "position", "active")
    list_filter = ("tournament", "active")
    list_select_related = ("tournament",)
    search_fields = ("last_name", "first_name")  # never `notes`: host-only
    autocomplete_fields = ("tournament",)
    readonly_fields = ("created_at",)
    ordering = (models.F("position").asc(nulls_last=True), "last_name", "first_name", "id")


@admin.register(RefereeAvailability)
class RefereeAvailabilityAdmin(admin.ModelAdmin):
    list_display = ("referee", "starts_at", "ends_at")
    list_filter = ("referee__tournament",)
    list_select_related = ("referee", "referee__tournament")
    search_fields = ("referee__last_name", "referee__first_name")
    autocomplete_fields = ("referee",)
    readonly_fields = ("created_at",)


@admin.register(RefereeLeagueEligibility)
class RefereeLeagueEligibilityAdmin(admin.ModelAdmin):
    list_display = ("referee", "league")
    list_filter = ("league__tournament", "league")
    list_select_related = ("referee", "league", "league__tournament")
    search_fields = ("referee__last_name", "referee__first_name", "league__name")
    autocomplete_fields = ("referee", "league")
    readonly_fields = ("created_at",)


@admin.register(RefereeTeamConflict)
class RefereeTeamConflictAdmin(HostOnlyFieldMixin, admin.ModelAdmin):
    host_only_field = "reason"  # may carry relationship PII: never listed/searched
    list_display = ("referee", "team")
    list_filter = ("team__league__tournament",)
    list_select_related = ("referee", "team", "team__league", "team__league__tournament")
    search_fields = ("referee__last_name", "referee__first_name", "team__name")
    autocomplete_fields = ("referee", "team")
    readonly_fields = ("created_at",)

    def tournament_id_of(self, obj):
        return None if obj.team_id is None else obj.team.league.tournament_id


@admin.register(MatchReferee)
class MatchRefereeAdmin(admin.ModelAdmin):
    list_display = ("match", "referee", "role", "assigned_at")
    list_filter = ("role", "match__stage__league__tournament", "match__stage")
    list_select_related = (
        "match",
        "match__stage",
        "match__stage__league",
        "match__stage__league__tournament",
        "referee",
    )
    search_fields = ("match__code", "referee__last_name", "referee__first_name")
    autocomplete_fields = ("match", "referee")
    readonly_fields = ("assigned_at",)


@admin.register(ScheduleTemplate)
class ScheduleTemplateAdmin(FrozenOneToOneMixin, admin.ModelAdmin):
    frozen_field = "tournament"
    list_display = (
        "tournament",
        "default_match_duration",
        "break_between_matches",
        "autoplace_enabled",
    )
    list_filter = ("autoplace_enabled",)
    list_select_related = ("tournament",)
    search_fields = ("tournament__name",)
    autocomplete_fields = ("tournament",)


@admin.register(LeagueInspectionProfile)
class LeagueInspectionProfileAdmin(FrozenOneToOneMixin, admin.ModelAdmin):
    frozen_field = "league"
    list_display = ("league", "category", "robots_per_team", "created_at")
    list_filter = ("category", "league__tournament")
    list_select_related = ("league", "league__tournament")


@admin.register(Robot)
class RobotAdmin(admin.ModelAdmin):
    """The feature UI never deletes robots; surplus rows are removed here."""

    list_display = ("team", "number", "name", "created_at")
    list_filter = ("team__league__tournament",)
    list_select_related = ("team",)
    search_fields = ("team__name", "name")


@admin.register(Module)
class ModuleAdmin(admin.ModelAdmin):
    list_display = ("mac_address", "module_type", "label", "tournament", "robot")
    list_filter = ("tournament", "module_type")
    list_select_related = ("tournament", "robot", "robot__team")
    search_fields = ("mac_address", "label")


@admin.register(Inspection)
class InspectionAdmin(admin.ModelAdmin):
    list_display = ("robot", "inspection_date", "result", "inspected_by")
    list_filter = ("result", "robot__team__league__tournament")
    list_select_related = ("robot", "robot__team", "inspected_by")
    date_hierarchy = "inspection_date"


@admin.register(InspectionMeasurement)
class InspectionMeasurementAdmin(admin.ModelAdmin):
    list_display = ("inspection", "criterion_key", "value_number", "value_bool", "passed")
    list_filter = ("passed", "criterion_key")
    list_select_related = ("inspection", "inspection__robot", "inspection__robot__team")


@admin.register(RobotPhoto)
class RobotPhotoAdmin(admin.ModelAdmin):
    list_display = ("robot", "caption", "inspection", "uploaded_by", "created_at")
    list_select_related = ("robot", "robot__team", "inspection", "uploaded_by")
