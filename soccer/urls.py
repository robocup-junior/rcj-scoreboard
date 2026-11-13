"""Soccer routes, mounted at /t/<slug>/ beside ``core.tournament_urls`` (namespace ``soccer``)."""

from django.urls import include, path

from core.models import League
from core.views.sport import SportOverviewView
from core.views.volunteer import SoccerVolunteerListView
from soccer.views import (
    advance,
    award_ranking,
    display,
    inspection,
    inspection_checklists,
    match_edit,
    overall_results,
    progress,
    public_schedule,
    publish,
    refplan,
    rest_clashes,
    results_entry,
    ripple,
    schedule,
    standings,
)

app_name = "soccer"

match_patterns = [
    path("schedule/", schedule.MatchScheduleView.as_view(), name="match_schedule"),
    path("edit/", match_edit.MatchEditView.as_view(), name="match_edit"),
    path(
        "referee-app/",
        match_edit.MatchCapabilityTokenCreateView.as_view(),
        name="match_referee_app",
    ),
    path(
        "referee-app/revoke/",
        match_edit.MatchCapabilityTokenRevokeView.as_view(),
        name="match_referee_app_revoke",
    ),
    path(
        "referees/assign/", match_edit.MatchRefereeAssignView.as_view(), name="match_referee_assign"
    ),
    path(
        "referees/<int:mr_pk>/remove/",
        match_edit.MatchRefereeRemoveView.as_view(),
        name="match_referee_remove",
    ),
    path(
        "referees/<int:mr_pk>/pin/",
        match_edit.MatchRefereePinView.as_view(),
        name="match_referee_pin",
    ),
    path(
        "inspection/confirm/",
        match_edit.MatchInspectionConfirmView.as_view(),
        name="match_inspection_confirm",
    ),
    path("result.json", results_entry.MatchResultJSONView.as_view(), name="match_result_json"),
    # GET on /confirm/ renders the confirmation, POST on /reopen/ performs it.
    path("reopen/", match_edit.MatchReopenView.as_view(), name="match_reopen"),
    path("reopen/confirm/", match_edit.MatchReopenView.as_view(), name="match_reopen_confirm"),
]

# Numbers are told apart from the old stage-local codes by being digits only.

robot_patterns = [
    path("", inspection.RobotInspectionView.as_view(), name="robot_inspection"),
    path(
        "modules/register/",
        inspection.RobotModuleRegisterView.as_view(),
        name="robot_module_register",
    ),
    path("modules/attach/", inspection.RobotModuleAttachView.as_view(), name="robot_module_attach"),
    path(
        "modules/<int:module_pk>/detach/",
        inspection.RobotModuleDetachView.as_view(),
        name="robot_module_detach",
    ),
    path("rename/", inspection.RobotRenameView.as_view(), name="robot_rename"),
    path(
        "inspection/delete/",
        inspection.RobotInspectionDeleteView.as_view(),
        name="robot_inspection_delete",
    ),
    path(
        "inspection/clear/",
        inspection.RobotInspectionClearView.as_view(),
        name="robot_inspection_clear",
    ),
    path("photos/", inspection.RobotPhotoUploadView.as_view(), name="robot_photo_upload"),
    path(
        "photos/<int:photo_pk>/image/",
        inspection.RobotPhotoServeView.as_view(),
        name="robot_photo_image",
    ),
    path(
        "photos/<int:photo_pk>/delete/",
        inspection.RobotPhotoDeleteView.as_view(),
        name="robot_photo_delete",
    ),
]

league_patterns = [
    path("stages/<int:pk>/schedule/", schedule.StageScheduleView.as_view(), name="stage_schedule"),
    path("stages/<int:pk>/ripple/", ripple.StageRippleView.as_view(), name="stage_ripple"),
    path(
        "stages/<int:pk>/rest-clashes/",
        rest_clashes.StageRestClashesView.as_view(),
        name="stage_rest_clashes",
    ),
    path(
        "inspection/",
        inspection.LeagueInspectionDashboardView.as_view(),
        name="inspection_dashboard",
    ),
    path(
        "inspection/profile/",
        inspection._InspectionSettingsRedirect.as_view(),
        name="inspection_profile",
    ),
    path(
        "inspection/items/",
        inspection._InspectionSettingsRedirect.as_view(),
        name="inspection_items",
    ),
    path(
        "inspection/surplus-robots/",
        inspection.InspectionSurplusRobotsView.as_view(),
        name="inspection_surplus_robots",
    ),
    path(
        "inspection/scan/",
        inspection.InspectionScanRobotView.as_view(),
        name="inspection_scan_robot",
    ),
    path("inspection/teams/<int:team_pk>/robots/<int:number>/", include(robot_patterns)),
    path("display/", display.LeagueNextMatchesView.as_view(), name="league_next_matches"),
    path("standings/", standings.LeagueStandingsRedirectView.as_view(), name="league_standings"),
    path(
        "stages/<int:pk>/standings/", standings.StageStandingsView.as_view(), name="stage_standings"
    ),
    path("award-ranking/", award_ranking.AwardRankingView.as_view(), name="award_ranking"),
    path(
        "award-ranking/scores/",
        award_ranking.AwardScoreEntryView.as_view(),
        name="award_scores",
    ),
    path(
        "award-ranking/settings/",
        award_ranking.AwardRankingSettingsView.as_view(),
        name="award_ranking_settings",
    ),
    path(
        "stages/<int:pk>/standings/override/",
        overall_results.PlaceOverrideView.as_view(),
        name="place_override",
    ),
    path(
        "stages/<int:pk>/standings/qualify-override/",
        overall_results.QualifyOverrideView.as_view(),
        name="qualify_override",
    ),
    path(
        "final-ranking/publish/",
        overall_results.FinalRankingPublishView.as_view(),
        name="final_ranking_publish",
    ),
    path(
        "award-ranking/gameplay-override/",
        award_ranking.AwardGameplayOverrideView.as_view(),
        name="award_ranking_gameplay_override",
    ),
    path(
        "award-ranking/override/",
        award_ranking.AwardOverrideView.as_view(),
        name="award_ranking_override",
    ),
    path(
        "award-ranking/publish/",
        overall_results.AwardsPublishView.as_view(),
        name="award_ranking_publish",
    ),
    path("stages/<int:pk>/progress/", progress.StageProgressView.as_view(), name="stage_progress"),
    path("stages/<int:pk>/publish/", publish.StagePublishView.as_view(), name="stage_publish"),
    path("stages/<int:pk>/advance/", advance.AdvanceConfirmView.as_view(), name="advance_confirm"),
    path(
        "stages/<int:pk>/advance/preview/",
        advance.AdvancePreviewView.as_view(),
        name="advance_preview",
    ),
    path(
        "stages/<int:pk>/advance/teams/", advance.AdvanceTeamsView.as_view(), name="advance_teams"
    ),
    path(
        "stages/<int:pk>/advance/seeding/",
        advance.AdvanceSeedingView.as_view(),
        name="advance_seeding",
    ),
    path(
        "stages/<int:pk>/advance/pairings/",
        advance.AdvancePairingsView.as_view(),
        name="advance_pairings",
    ),
    path(
        "stages/<int:pk>/advance/generate/",
        advance.AdvanceGenerateView.as_view(),
        name="advance_generate",
    ),
    path(
        "stages/<int:pk>/advance/placement/",
        advance.AdvancePlacementView.as_view(),
        name="advance_placement",
    ),
    path(
        "stages/<int:pk>/advance/report/",
        advance.AdvanceReportView.as_view(),
        name="advance_report",
    ),
]

urlpatterns = [
    path("soccer/", SportOverviewView.as_view(sport=League.Type.SOCCER), name="landing"),
    path("soccer/award-ranking/", award_ranking.AwardLandingView.as_view(), name="award_landing"),
    path(
        "soccer/volunteers/",
        SoccerVolunteerListView.as_view(),
        name="volunteers",
    ),
    path("referees/plan/", refplan.RefereePlanView.as_view(), name="referee_plan"),
    path(
        "referees/plan/<int:draft_pk>/",
        refplan.RefereePlanPreviewView.as_view(),
        name="referee_plan_preview",
    ),
    path(
        "referees/plan/<int:draft_pk>/apply/",
        refplan.RefereePlanApplyView.as_view(),
        name="referee_plan_apply",
    ),
    path("display/", display.NextMatchesView.as_view(), name="next_matches"),
    path("schedule/", public_schedule.ScheduleView.as_view(), name="schedule"),
    path("matches/enter/", results_entry.MatchResultsEntryView.as_view(), name="results_entry"),
    path("matches/<int:number>/", include(match_patterns)),
    # The popup looks a match up by whatever was typed: a number or an old code.
    path(
        "matches/by/<str:ref>/entry-row/",
        results_entry.MatchEntryRowView.as_view(),
        name="match_entry_row",
    ),
    # Old addresses (/matches/SE%232%3A07/...) redirect to the number form.
    path(
        "matches/<str:code>/",
        match_edit.LegacyMatchCodeRedirectView.as_view(),
        name="match_code_redirect",
    ),
    path(
        "matches/<str:code>/<path:rest>",
        match_edit.LegacyMatchCodeRedirectView.as_view(),
        name="match_code_redirect_path",
    ),
    path(
        "enter-result/",
        results_entry.DashboardJumpToMatchView.as_view(),
        name="dashboard_jump_to_match",
    ),
    path("leagues/<str:abbrev>/", include(league_patterns)),
    path("inspection/modules/", inspection.ModuleRegistryView.as_view(), name="inspection_modules"),
    path(
        "inspection/checklists/",
        inspection_checklists.ChecklistListView.as_view(),
        name="inspection_checklists",
    ),
    path(
        "inspection/checklists/new/<str:kind>/",
        inspection_checklists.ChecklistCreateView.as_view(),
        name="inspection_checklist_new",
    ),
    path(
        "inspection/checklists/<int:pk>/",
        inspection_checklists.ChecklistEditView.as_view(),
        name="inspection_checklist_edit",
    ),
    path(
        "inspection/checklists/<int:pk>/copy/",
        inspection_checklists.ChecklistCopyView.as_view(),
        name="inspection_checklist_copy",
    ),
    path(
        "inspection/checklists/<int:pk>/delete/",
        inspection_checklists.ChecklistDeleteView.as_view(),
        name="inspection_checklist_delete",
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
]
