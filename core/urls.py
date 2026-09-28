"""Root-mounted URLs for the core app."""

from django.urls import path

from core.views import catigoal_import, tournament

app_name = "core"

urlpatterns = [
    path("", tournament.HomeView.as_view(), name="home"),
    path(
        "tournaments/new/",
        tournament.TournamentCreateView.as_view(),
        name="tournament_create",
    ),
    path(
        "tournaments/import-catigoal/",
        catigoal_import.CatigoalImportPreviewView.as_view(),
        name="catigoal_import",
    ),
    path(
        "tournaments/import-catigoal/confirm/",
        catigoal_import.CatigoalImportConfirmView.as_view(),
        name="catigoal_import_confirm",
    ),
]
