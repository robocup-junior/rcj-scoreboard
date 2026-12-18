from django.apps import AppConfig


class RescueConfig(AppConfig):
    name = "rescue"

    def ready(self):
        from django.db.models.signals import post_save

        from core.models import Stage
        from core.standings_pdf import tables
        from inspection.sports import register
        from rescue import (
            calendar_feed,  # noqa: F401  (registers the runs provider)
            calendar_moves,  # noqa: F401  (registers the runs' calendar mover)
            inspection_gate,
        )
        from rescue.maps.tile_library.stage_tiles import rules_saved
        from rescue.rules.adapters import binds  # noqa: F401  (registers the judge-screen binds)
        from rescue.rules.models import RescueRuleSet, RescueStageRules
        from rescue.rules.service import stage_saved
        from rescue.views.ranking import pdf_tables

        post_save.connect(stage_saved, sender=Stage, dispatch_uid="rescue_stage_rules")
        # A rule change (another rule set for a stage, or its rules saved) makes the links of the
        # stage's tiles to inputs the rules lack none.
        for model in (RescueRuleSet, RescueStageRules):
            post_save.connect(rules_saved, sender=model, dispatch_uid=f"rescue_tile_links_{model}")
        tables.register("rescue", pdf_tables)
        register("rescue", inspection_gate.KIND)
        inspection_gate.KIND.connect_signals()

        from core.setup import tournament_export
        from rescue.views import tournament_export as export_provider

        tournament_export.register("rescue", export_provider)
