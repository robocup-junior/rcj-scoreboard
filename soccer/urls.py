"""HTML URLs for the soccer app.

Mounted from ``rcj_scoreboard/urls.py`` under ``/t/<slug:slug>/`` as a
sibling of ``core.tournament_urls`` — both includes share the same
prefix and their pattern sets union.
"""

from django.urls import path

from soccer import views

app_name = "soccer"

urlpatterns = [
    path(
        "matches/<str:code>/edit/",
        views.MatchEditView.as_view(),
        name="match_edit",
    ),
    path(
        "enter-result/",
        views.DashboardJumpToMatchView.as_view(),
        name="dashboard_jump_to_match",
    ),
    path(
        "matches/enter/",
        views.MatchResultsEntryView.as_view(),
        name="results_entry",
    ),
    path(
        "matches/<str:code>/result.json",
        views.MatchResultJSONView.as_view(),
        name="match_result_json",
    ),
    path(
        "matches/<str:code>/reopen/confirm/",
        views.MatchReopenConfirmView.as_view(),
        name="match_reopen_confirm",
    ),
    path(
        "matches/<str:code>/reopen/",
        views.MatchReopenView.as_view(),
        name="match_reopen",
    ),
]
