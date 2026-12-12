"""Scoring graph URLs, mounted in the ``documents`` namespace (``documents.urls``)."""

from django.urls import path

from documents.graphs import views

#: Under ``/t/<slug>/``.
tournament_urls = [
    path("documents/scoring-graphs/", views.TournamentGraphsView.as_view(), name="scoring_graphs"),
    path(
        "documents/scoring-graphs/<int:pk>/",
        views.ScoringGraphEditView.as_view(),
        name="scoring_graph_edit",
    ),
    path(
        "documents/scoring-graphs/open/<str:kind>/<int:pk>/",
        views.ScoringGraphOpenView.as_view(),
        name="scoring_graph_open",
    ),
]

#: The site library, no tournament in the URL.
site_urls = [
    path("scoring-graphs/", views.SiteGraphsView.as_view(), name="scoring_library"),
    path(
        "scoring-graphs/<int:pk>/",
        views.ScoringLibraryEditView.as_view(),
        name="scoring_library_edit",
    ),
    path(
        "scoring-graphs/<int:pk>/copy/",
        views.LibraryCopyGraphView.as_view(),
        name="scoring_library_copy",
    ),
]
