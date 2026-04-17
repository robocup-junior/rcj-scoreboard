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
    list_filter = ("stage__league__tournament", "stage__league")
    list_select_related = ("stage", "stage__league", "stage__league__tournament")
    search_fields = ("stage__name", "stage__league__name")
    autocomplete_fields = ("stage", "seed_source_stage")
    readonly_fields = ("auto_seeded_at",)
