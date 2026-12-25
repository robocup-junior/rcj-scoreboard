from django.apps import AppConfig


class DocumentsConfig(AppConfig):
    name = "documents"

    def ready(self):
        from core import league_apps
        from core.notifications.passes import register_planner
        from documents import todo
        from documents.review_digest import review_digests

        league_apps.register(league_apps.LeagueApp(key="documents", every_sport=True, todo=todo))
        register_planner("review digest", review_digests)

        from django.db.models.signals import post_save

        post_save.connect(
            _league_graph, sender="core.League", dispatch_uid="documents.league_scoring_graph"
        )


def _league_graph(sender, instance, created, raw=False, **kwargs):
    """Every new league gets its scoring graph with it, however it was added (the league form, the
    setup wizard, a tournament copy, an import): the site library graph of its kind, else the
    empty graph (``documents.graphs.library.ensure_graph``)."""
    if created and not raw:
        from documents.graphs import library

        library.ensure_graph(instance)
