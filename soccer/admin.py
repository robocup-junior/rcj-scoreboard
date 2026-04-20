from django.contrib import admin
from django.db import models

from soccer.models import (
    Match,
    Referee,
    RefereeAvailability,
    RefereeLeagueEligibility,
    RefereeTeamConflict,
    SoccerStageConfig,
    VenueAvailability,
)


@admin.register(SoccerStageConfig)
class SoccerStageConfigAdmin(admin.ModelAdmin):
    list_display = (
        "stage",
        "rr_legs",
        "swiss_rounds",
        "se_bracket_size",
        "num_qualifiers",
        "seed_source_stage",
    )
    list_filter = ("stage__league__tournament",)
    # list_display renders both `stage` and `seed_source_stage`, each of
    # whose __str__ reads `league.name` — without these the changelist
    # is an N+1 trap on larger tournaments.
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

    def get_readonly_fields(self, request, obj=None):
        """Freeze ``stage`` on the change form.

        ``stage`` is the OneToOne target. Mutating it after creation
        either collides with an existing config (IntegrityError) or
        strands the old stage's config. The OneToOne validator catches
        the collision case, but freezing the field removes the foot-gun
        from the admin entirely.
        """
        base = list(super().get_readonly_fields(request, obj))
        if obj is not None and "stage" not in base:
            base.append("stage")
        return tuple(base)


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
    # Every list_display column that dereferences an FK needs a select_related
    # hop here; otherwise the changelist is an N+1 trap on larger stages.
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
    readonly_fields = ("code", "version", "created_at", "updated_at")


@admin.register(Referee)
class RefereeAdmin(admin.ModelAdmin):
    list_display = (
        "last_name",
        "first_name",
        "tournament",
        "position",
        "active",
    )
    list_filter = ("tournament", "active")
    list_select_related = ("tournament",)
    # `notes` intentionally excluded from search_fields — it is host-only
    # and must not be indexed into the admin search surface that editors
    # can observe via URL guessing or shared screens.
    search_fields = ("last_name", "first_name")
    autocomplete_fields = ("tournament",)
    readonly_fields = ("created_at",)
    ordering = (
        models.F("position").asc(nulls_last=True),
        "last_name",
        "first_name",
        "id",
    )

    def _user_can_see_notes(self, request, obj):
        """Host-only visibility gate for ``notes`` (spec §14 + design Q2).

        - Superusers always see the field.
        - On the change form (obj is set), require a host membership in
          THAT referee's tournament.
        - On the add form (obj is None), accept any host membership —
          we have no specific tournament to gate against yet.
        """
        user = request.user
        if user.is_superuser:
            return True
        # Local import: avoid a core→soccer import cycle at module load.
        from core.models import TournamentMembership

        qs = TournamentMembership.objects.filter(user=user, role=TournamentMembership.Role.HOST)
        if obj is not None:
            qs = qs.filter(tournament=obj.tournament)
        return qs.exists()

    def get_fields(self, request, obj=None):
        fields = list(super().get_fields(request, obj))
        if not self._user_can_see_notes(request, obj):
            fields = [f for f in fields if f != "notes"]
        return fields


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
class RefereeTeamConflictAdmin(admin.ModelAdmin):
    list_display = ("referee", "team", "reason")
    list_filter = ("team__league__tournament",)
    list_select_related = ("referee", "team", "team__league", "team__league__tournament")
    search_fields = ("referee__last_name", "referee__first_name", "team__name")
    autocomplete_fields = ("referee", "team")
    readonly_fields = ("created_at",)
