"""Root-mounted URLs for the core app."""

from django.urls import path

from core import catigoal_import_views, tournament_views

app_name = "core"

urlpatterns = [
    path("", tournament_views.HomeView.as_view(), name="home"),
    path(
        "tournaments/new/",
        tournament_views.TournamentCreateView.as_view(),
        name="tournament_create",
    ),
    path(
        "tournaments/import-catigoal/",
        catigoal_import_views.CatigoalImportPreviewView.as_view(),
        name="catigoal_import",
    ),
    path(
        "tournaments/import-catigoal/confirm/",
        catigoal_import_views.CatigoalImportConfirmView.as_view(),
        name="catigoal_import_confirm",
    ),
]
