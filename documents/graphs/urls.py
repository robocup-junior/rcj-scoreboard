"""Scoring graph library URLs, mounted in the ``documents`` namespace (``documents.urls``): site
admins, no tournament in the URL. A league's graph is a tab of its Ranking page."""

from django.urls import path

from documents.graphs import views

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
