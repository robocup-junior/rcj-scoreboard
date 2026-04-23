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
    # Both URL names route to the same view — GET on the confirm URL
    # renders the confirmation page, POST on the action URL runs the
    # reopen. Keeping two distinct paths matches the form's existing
    # `action=` + the template's Cancel link without renaming either.
    path(
        "matches/<str:code>/reopen/confirm/",
        views.MatchReopenView.as_view(),
        name="match_reopen_confirm",
    ),
    path(
        "matches/<str:code>/reopen/",
        views.MatchReopenView.as_view(),
        name="match_reopen",
    ),
]
