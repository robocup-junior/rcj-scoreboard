"""Soccer routes, mounted at /t/<slug>/ beside ``core.tournament_urls`` (namespace ``soccer``)."""

from django.urls import include, path

from core.models import League
from core.views.jump import JumpView
from core.views.people import SoccerPeopleListView
from core.views.sport import SportOverviewView
from soccer.results import ranking_page
from soccer.views import (
    advance,
    award_ranking,
    display,
    inspection,
    live,
    live_section,
    match_edit,
    overall_results,
    overlay,
    progress,
    public_schedule,
    publish,
    refplan,
    rest_clashes,
    results_entry,
    ripple,
    schedule,
    standings,
    team_notes,
)

app_name = "soccer"

match_patterns = [
    path("schedule/", schedule.MatchScheduleView.as_view(), name="match_schedule"),
    path("review-note/", team_notes.MatchNoteReviewView.as_view(), name="match_note_review"),
    path("edit/", match_edit.MatchEditView.as_view(), name="match_edit"),
    path("teams/", match_edit.MatchTeamsView.as_view(), name="match_teams"),
    path(
        "referee-app/",
        match_edit.MatchCapabilityTokenCreateView.as_view(),
        name="match_referee_app",
    ),
    path(
        "referee-app/open/",
        match_edit.MatchRefereeAppOpenView.as_view(),
        name="match_referee_app_open",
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

# The robot's modules: the soccer part of a robot's team page (the page itself is inspection:team).
robot_patterns = [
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
        "inspection/surplus-robots/",
        inspection.InspectionSurplusRobotsView.as_view(),
        name="inspection_surplus_robots",
    ),
    path("inspection/teams/<int:team_pk>/robots/<int:number>/", include(robot_patterns)),
    path("display/", display.LeagueNextMatchesView.as_view(), name="league_next_matches"),
    path("standings/", standings.LeagueStandingsView.as_view(), name="league_standings"),
    path(
        "stages/<int:pk>/standings/", standings.StageStandingsView.as_view(), name="stage_standings"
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
    path("soccer/ranking/", ranking_page.OverallView.as_view(), name="ranking_overall"),
    path("soccer/ranking/graph/", ranking_page.GraphView.as_view(), name="ranking_graph"),
    path(
        "soccer/ranking/graph/<int:league>/",
        ranking_page.GraphEditView.as_view(),
        name="ranking_graph_edit",
    ),
    path("soccer/ranking/matches/", ranking_page.MatchesView.as_view(), name="ranking_matches"),
    path(
        "soccer/ranking/documents/", ranking_page.DocumentsView.as_view(), name="ranking_documents"
    ),
    path(
        "soccer/ranking/interviews/",
        ranking_page.InterviewsView.as_view(),
        name="ranking_interviews",
    ),
    path(
        "soccer/people/",
        SoccerPeopleListView.as_view(),
        name="people",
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
    path("overlay/", overlay.OverlaysView.as_view(), name="overlays"),
    path("overlay/<int:pk>/", overlay.FieldOverlayView.as_view(), name="field_overlay"),
    path("schedule/", public_schedule.ScheduleView.as_view(), name="schedule"),
    path("live.json", live.LiveScoresView.as_view(), name="live_scores"),
    path("live/", live_section.LiveNowView.as_view(), name="live_now"),
    path("live/outages/", live_section.LiveOutagesView.as_view(), name="live_outages"),
    path("live/reliability/", live_section.LiveReliabilityView.as_view(), name="live_reliability"),
    path("live/settings/", live_section.LiveSettingsView.as_view(), name="live_settings"),
    path("live-dropouts.json", live.LiveDropoutsView.as_view(), name="live_dropouts"),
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
        JumpView.as_view(),
        name="dashboard_jump_to_match",
    ),
    path("leagues/<str:abbrev>/", include(league_patterns)),
    path("modules/", inspection.ModuleRegistryView.as_view(), name="modules"),
    path("modules/<int:pk>/edit/", inspection.ModuleEditView.as_view(), name="module_edit"),
    path("modules/<int:pk>/delete/", inspection.ModuleDeleteView.as_view(), name="module_delete"),
]
