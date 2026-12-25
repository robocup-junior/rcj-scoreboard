from django.apps import AppConfig


class SoccerConfig(AppConfig):
    name = "soccer"

    def ready(self):
        from core import league_apps
        from core.notifications.passes import register_planner
        from soccer import todo
        from soccer.calendar.feed import SoccerFeed
        from soccer.calendar.mover import MOVER
        from soccer.inspection_gate import KIND
        from soccer.league_provisioning import provision_catalog_league
        from soccer.publish.notices import notices
        from soccer.referees.conflict_alerts import notify_new_conflicts
        from soccer.results import tournament_export
        from soccer.views.standings import pdf_tables

        league_apps.register(
            league_apps.LeagueApp(
                key="soccer",
                calendar=SoccerFeed(),
                mover=MOVER,
                occasions=KIND,
                todo=todo,
                export=tournament_export,
                notices=notices,
                standings_tables=pdf_tables,
                provision=provision_catalog_league,
            )
        )
        KIND.connect_signals()
        # Toasts, for the changes that did not call it themselves: no mail to forecast.
        register_planner(
            "referee conflicts",
            lambda tournament, now: [],
            write=lambda tournament, now: notify_new_conflicts(tournament),
        )
