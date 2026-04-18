"""URL routes mounted at /t/<slug>/ for tournament-scope views (#10).

Replaces the vacated public.urls mount; #30 will re-introduce public
pages (standings / schedule / matches) under a fresh mounting strategy.
"""

from django.urls import path

from core import league_views, team_import_views, team_views, tournament_views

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
    path(
        "leagues/",
        league_views.LeagueListView.as_view(),
        name="league_list",
    ),
    path(
        "leagues/new/",
        league_views.LeagueCreateView.as_view(),
        name="league_create",
    ),
    path(
        "leagues/reorder/",
        league_views.LeagueReorderView.as_view(),
        name="league_reorder",
    ),
    path(
        "leagues/<str:abbrev>/",
        league_views.LeagueDetailView.as_view(),
        name="league_detail",
    ),
    path(
        "leagues/<str:abbrev>/edit/",
        league_views.LeagueUpdateView.as_view(),
        name="league_edit",
    ),
    path(
        "leagues/<str:abbrev>/delete/",
        league_views.LeagueDeleteView.as_view(),
        name="league_delete",
    ),
    path(
        "leagues/<str:abbrev>/stages/new/",
        league_views.StageCreateView.as_view(),
        name="stage_create",
    ),
    path(
        "leagues/<str:abbrev>/stages/reorder/",
        league_views.StageReorderView.as_view(),
        name="stage_reorder",
    ),
    path(
        "leagues/<str:abbrev>/stages/<int:pk>/edit/",
        league_views.StageUpdateView.as_view(),
        name="stage_edit",
    ),
    path(
        "leagues/<str:abbrev>/stages/<int:pk>/delete/",
        league_views.StageDeleteView.as_view(),
        name="stage_delete",
    ),
    path(
        "leagues/<str:abbrev>/teams/",
        team_views.TeamListView.as_view(),
        name="team_list",
    ),
    path(
        "leagues/<str:abbrev>/teams/new/",
        team_views.TeamCreateView.as_view(),
        name="team_create",
    ),
    path(
        "leagues/<str:abbrev>/teams/<int:pk>/edit/",
        team_views.TeamUpdateView.as_view(),
        name="team_edit",
    ),
    path(
        "leagues/<str:abbrev>/teams/<int:pk>/delete/",
        team_views.TeamDeleteView.as_view(),
        name="team_delete",
    ),
    path(
        "leagues/<str:abbrev>/teams/import/",
        team_import_views.TeamImportUploadView.as_view(),
        name="team_import",
    ),
    path(
        "leagues/<str:abbrev>/teams/import/confirm/",
        team_import_views.TeamImportConfirmView.as_view(),
        name="team_import_confirm",
    ),
]
