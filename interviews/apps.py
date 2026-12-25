from django.apps import AppConfig


class InterviewsConfig(AppConfig):
    name = "interviews"

    def ready(self):
        from core import league_apps
        from interviews import todo

        league_apps.register(league_apps.LeagueApp(key="interviews", every_sport=True, todo=todo))
