from django.apps import AppConfig


class InspectionConfig(AppConfig):
    name = "inspection"

    def ready(self):
        from core import league_apps
        from inspection import todo

        league_apps.register(league_apps.LeagueApp(key="inspection", every_sport=True, todo=todo))
