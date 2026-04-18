"""URL routes mounted at /t/<slug>/ for tournament-scope views (#10).

Replaces the vacated public.urls mount; #30 will re-introduce public
pages (standings / schedule / matches) under a fresh mounting strategy.
"""

from django.urls import path

from core import tournament_views

app_name = "tournament"

urlpatterns = [
    path(
        "",
        tournament_views.TournamentDashboardView.as_view(),
        name="dashboard",
    ),
    path(
        "edit/",
        tournament_views.TournamentUpdateView.as_view(),
        name="edit",
    ),
    path(
        "delete/",
        tournament_views.TournamentDeleteView.as_view(),
        name="delete",
    ),
]
