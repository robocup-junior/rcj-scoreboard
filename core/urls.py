"""Root-mounted URLs for the core app."""

from django.urls import path

from core import tournament_views

app_name = "core"

urlpatterns = [
    path("", tournament_views.HomeView.as_view(), name="home"),
    path(
        "tournaments/new/",
        tournament_views.TournamentCreateView.as_view(),
        name="tournament_create",
    ),
]
