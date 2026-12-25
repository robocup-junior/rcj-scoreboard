from django.apps import AppConfig


class RescueConfig(AppConfig):
    name = "rescue"

    def ready(self):
        from django.db.models.signals import post_save

        from core import league_apps
        from core.models import Stage
        from rescue import todo
        from rescue.calendar_feed import RescueFeed
        from rescue.calendar_moves import MOVER
        from rescue.inspection_gate import KIND
        from rescue.league_provisioning import provision_rescue_league
        from rescue.maps.tile_library.stage_tiles import rules_saved
        from rescue.notices import notices
        from rescue.rules.adapters import binds  # noqa: F401  (registers the judge-screen binds)
        from rescue.rules.models import RescueRuleSet, RescueStageRules
        from rescue.rules.service import stage_saved
        from rescue.views import tournament_export
        from rescue.views.ranking import pdf_tables

        league_apps.register(
            league_apps.LeagueApp(
                key="rescue",
                calendar=RescueFeed(),
                mover=MOVER,
                occasions=KIND,
                todo=todo,
                export=tournament_export,
                notices=notices,
                standings_tables=pdf_tables,
                provision=lambda league, *, entry, subleague: provision_rescue_league(
                    league, subleague
                ),
            )
        )
        KIND.connect_signals()
        post_save.connect(stage_saved, sender=Stage, dispatch_uid="rescue_stage_rules")
        # A rule change (another rule set for a stage, or its rules saved) makes the links of the
        # stage's tiles to inputs the rules lack none.
        for model in (RescueRuleSet, RescueStageRules):
            post_save.connect(rules_saved, sender=model, dispatch_uid=f"rescue_tile_links_{model}")
