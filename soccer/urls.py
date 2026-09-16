"""HTML URLs for the soccer app.

Mounted from ``rcj_scoreboard/urls.py`` under ``/t/<slug:slug>/`` as a
sibling of ``core.tournament_urls`` — both includes share the same
prefix and their pattern sets union.
"""

from django.urls import path

from soccer.views import (
    advance,
    inspection,
    match_edit,
    progress,
    results_entry,
    standings,
)

app_name = "soccer"

urlpatterns = [
    path(
        "matches/<str:code>/edit/",
        match_edit.MatchEditView.as_view(),
        name="match_edit",
    ),
    path(
        "matches/<str:code>/referee-app/",
        match_edit.MatchCapabilityTokenCreateView.as_view(),
        name="match_referee_app",
    ),
    path(
        "matches/<str:code>/referees/assign/",
        match_edit.MatchRefereeAssignView.as_view(),
        name="match_referee_assign",
    ),
    path(
        "matches/<str:code>/referees/<int:mr_pk>/remove/",
        match_edit.MatchRefereeRemoveView.as_view(),
        name="match_referee_remove",
    ),
    path(
        "enter-result/",
        results_entry.DashboardJumpToMatchView.as_view(),
        name="dashboard_jump_to_match",
    ),
    path(
        "matches/enter/",
        results_entry.MatchResultsEntryView.as_view(),
        name="results_entry",
    ),
    path(
        "matches/<str:code>/result.json",
        results_entry.MatchResultJSONView.as_view(),
        name="match_result_json",
    ),
    # Both URL names route to the same view — GET on the /confirm/
    # URL renders the confirmation page, POST on the action URL runs
    # the reopen. Two distinct paths, one implementation: the confirm
    # URL is the user-visible entry point (linked from the match-edit
    # page); the action URL is the form target.
    path(
        "matches/<str:code>/reopen/confirm/",
        match_edit.MatchReopenView.as_view(),
        name="match_reopen_confirm",
    ),
    path(
        "matches/<str:code>/reopen/",
        match_edit.MatchReopenView.as_view(),
        name="match_reopen",
    ),
    path(
        "leagues/<str:abbrev>/inspection/profile/",
        inspection.LeagueInspectionProfileView.as_view(),
        name="inspection_profile",
    ),
    path(
        "leagues/<str:abbrev>/inspection/",
        inspection.LeagueInspectionDashboardView.as_view(),
        name="inspection_dashboard",
    ),
    path(
        "leagues/<str:abbrev>/inspection/scan/",
        inspection.InspectionScanRobotView.as_view(),
        name="inspection_scan_robot",
    ),
    path(
        "leagues/<str:abbrev>/inspection/teams/<int:team_pk>/robots/<int:number>/",
        inspection.RobotInspectionView.as_view(),
        name="robot_inspection",
    ),
    path(
        "leagues/<str:abbrev>/inspection/teams/<int:team_pk>/robots/<int:number>/modules/register/",
        inspection.RobotModuleRegisterView.as_view(),
        name="robot_module_register",
    ),
    path(
        "leagues/<str:abbrev>/inspection/teams/<int:team_pk>/robots/<int:number>/modules/attach/",
        inspection.RobotModuleAttachView.as_view(),
        name="robot_module_attach",
    ),
    path(
        "leagues/<str:abbrev>/inspection/teams/<int:team_pk>/robots/<int:number>/modules/<int:module_pk>/detach/",
        inspection.RobotModuleDetachView.as_view(),
        name="robot_module_detach",
    ),
    path(
        "leagues/<str:abbrev>/inspection/teams/<int:team_pk>/robots/<int:number>/photos/",
        inspection.RobotPhotoUploadView.as_view(),
        name="robot_photo_upload",
    ),
    path(
        "leagues/<str:abbrev>/inspection/teams/<int:team_pk>/robots/<int:number>/photos/<int:photo_pk>/image/",
        inspection.RobotPhotoServeView.as_view(),
        name="robot_photo_image",
    ),
    path(
        "leagues/<str:abbrev>/inspection/teams/<int:team_pk>/robots/<int:number>/photos/<int:photo_pk>/delete/",
        inspection.RobotPhotoDeleteView.as_view(),
        name="robot_photo_delete",
    ),
    path(
        "inspection/modules/",
        inspection.ModuleRegistryView.as_view(),
        name="inspection_modules",
    ),
    path(
        "inspection/modules/<int:pk>/edit/",
        inspection.ModuleEditView.as_view(),
        name="inspection_module_edit",
    ),
    path(
        "inspection/modules/<int:pk>/delete/",
        inspection.ModuleDeleteView.as_view(),
        name="inspection_module_delete",
    ),
    path(
        "leagues/<str:abbrev>/standings/",
        standings.LeagueStandingsRedirectView.as_view(),
        name="league_standings",
    ),
    path(
        "leagues/<str:abbrev>/stages/<int:pk>/standings/",
        standings.StageStandingsView.as_view(),
        name="stage_standings",
    ),
    path(
        "leagues/<str:abbrev>/stages/<int:pk>/progress/",
        progress.StageProgressView.as_view(),
        name="stage_progress",
    ),
    path(
        "leagues/<str:abbrev>/stages/<int:pk>/advance/preview/",
        advance.AdvancePreviewView.as_view(),
        name="advance_preview",
    ),
    path(
        "leagues/<str:abbrev>/stages/<int:pk>/advance/",
        advance.AdvanceConfirmView.as_view(),
        name="advance_confirm",
    ),
    path(
        "leagues/<str:abbrev>/stages/<int:pk>/advance/report/",
        advance.AdvanceReportView.as_view(),
        name="advance_report",
    ),
]
