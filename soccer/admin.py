from django.contrib import admin

from soccer.models import SoccerStageConfig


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
