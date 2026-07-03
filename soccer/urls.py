"""HTML URLs for the soccer app.

Mounted from ``rcj_scoreboard/urls.py`` under ``/t/<slug:slug>/`` as a
sibling of ``core.tournament_urls`` — both includes share the same
prefix and their pattern sets union.
"""

from django.urls import path

from soccer import (
    advance_views,
    inspection_views,
    progress_views,
    standings_views,
    views,
)

app_name = "soccer"

urlpatterns = [
    path(
        "matches/<str:code>/edit/",
        views.MatchEditView.as_view(),
        name="match_edit",
    ),
    path(
        "matches/<str:code>/referee-app/",
        views.MatchCapabilityTokenCreateView.as_view(),
        name="match_referee_app",
    ),
    path(
        "matches/<str:code>/referees/assign/",
        views.MatchRefereeAssignView.as_view(),
        name="match_referee_assign",
    ),
    path(
        "matches/<str:code>/referees/<int:mr_pk>/remove/",
        views.MatchRefereeRemoveView.as_view(),
        name="match_referee_remove",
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
    # Both URL names route to the same view — GET on the /confirm/
    # URL renders the confirmation page, POST on the action URL runs
    # the reopen. Two distinct paths, one implementation: the confirm
    # URL is the user-visible entry point (linked from the match-edit
    # page); the action URL is the form target.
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
    path(
        "leagues/<str:abbrev>/inspection/profile/",
        inspection_views.LeagueInspectionProfileView.as_view(),
        name="inspection_profile",
    ),
    path(
        "leagues/<str:abbrev>/inspection/",
        inspection_views.LeagueInspectionDashboardView.as_view(),
        name="inspection_dashboard",
    ),
    path(
        "leagues/<str:abbrev>/inspection/scan/",
        inspection_views.InspectionScanRobotView.as_view(),
        name="inspection_scan_robot",
    ),
    path(
        "leagues/<str:abbrev>/inspection/teams/<int:team_pk>/robots/<int:number>/",
        inspection_views.RobotInspectionView.as_view(),
        name="robot_inspection",
    ),
    path(
        "leagues/<str:abbrev>/inspection/teams/<int:team_pk>/robots/<int:number>/modules/register/",
        inspection_views.RobotModuleRegisterView.as_view(),
        name="robot_module_register",
    ),
    path(
        "leagues/<str:abbrev>/inspection/teams/<int:team_pk>/robots/<int:number>/modules/attach/",
        inspection_views.RobotModuleAttachView.as_view(),
        name="robot_module_attach",
    ),
    path(
        "leagues/<str:abbrev>/inspection/teams/<int:team_pk>/robots/<int:number>/modules/<int:module_pk>/detach/",
        inspection_views.RobotModuleDetachView.as_view(),
        name="robot_module_detach",
    ),
    path(
        "leagues/<str:abbrev>/inspection/teams/<int:team_pk>/robots/<int:number>/photos/",
        inspection_views.RobotPhotoUploadView.as_view(),
        name="robot_photo_upload",
    ),
    path(
        "leagues/<str:abbrev>/inspection/teams/<int:team_pk>/robots/<int:number>/photos/<int:photo_pk>/image/",
        inspection_views.RobotPhotoServeView.as_view(),
        name="robot_photo_image",
    ),
    path(
        "leagues/<str:abbrev>/inspection/teams/<int:team_pk>/robots/<int:number>/photos/<int:photo_pk>/delete/",
        inspection_views.RobotPhotoDeleteView.as_view(),
        name="robot_photo_delete",
    ),
    path(
        "inspection/modules/",
        inspection_views.ModuleRegistryView.as_view(),
        name="inspection_modules",
    ),
    path(
        "inspection/modules/<int:pk>/edit/",
        inspection_views.ModuleEditView.as_view(),
        name="inspection_module_edit",
    ),
    path(
        "inspection/modules/<int:pk>/delete/",
        inspection_views.ModuleDeleteView.as_view(),
        name="inspection_module_delete",
    ),
    path(
        "leagues/<str:abbrev>/standings/",
        standings_views.LeagueStandingsRedirectView.as_view(),
        name="league_standings",
    ),
    path(
        "leagues/<str:abbrev>/stages/<int:pk>/standings/",
        standings_views.StageStandingsView.as_view(),
        name="stage_standings",
    ),
    path(
        "leagues/<str:abbrev>/stages/<int:pk>/progress/",
        progress_views.StageProgressView.as_view(),
        name="stage_progress",
    ),
    path(
        "leagues/<str:abbrev>/stages/<int:pk>/advance/preview/",
        advance_views.AdvancePreviewView.as_view(),
        name="advance_preview",
    ),
    path(
        "leagues/<str:abbrev>/stages/<int:pk>/advance/",
        advance_views.AdvanceConfirmView.as_view(),
        name="advance_confirm",
    ),
    path(
        "leagues/<str:abbrev>/stages/<int:pk>/advance/report/",
        advance_views.AdvanceReportView.as_view(),
        name="advance_report",
    ),
]
