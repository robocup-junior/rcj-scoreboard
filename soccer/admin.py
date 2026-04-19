from django.contrib import admin

from soccer.models import Match, SoccerStageConfig, VenueAvailability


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
