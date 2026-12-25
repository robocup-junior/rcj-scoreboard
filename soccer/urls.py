"""Soccer routes, mounted at /t/<slug>/ beside ``core.tournament_urls`` (namespace ``soccer``)."""

from django.urls import include, path

from core.models import League
from core.views.jump import JumpView
from core.views.people import SoccerPeopleListView
from core.views.sport import SportOverviewView
from core.web.routes import route
from documents.graphs.tab import ScoringGraphEditView, ScoringGraphListView
from documents.ranking_page import DocumentsRankingView
from interviews.ranking_page import InterviewsRankingView
from soccer.results import ranking_page
from soccer.views import (
    advance,
    award_ranking,
    display,
    inspection,
    match_edit,
    overall_results,
    progress,
    public_schedule,
    publish,
    refplan,
    rest_clashes,
    results_entry,
    schedule,
    standings,
    team_notes,
)

app_name = "soccer"

match_patterns = [
    route("schedule/", schedule.MatchScheduleView, "match_schedule"),
    route("review-note/", team_notes.MatchNoteReviewView, "match_note_review"),
    route("edit/", match_edit.MatchEditView, "match_edit"),
    route("teams/", match_edit.MatchTeamsView, "match_teams"),
    route("referee-app/", match_edit.MatchCapabilityTokenCreateView, "match_referee_app"),
    route(
        "referee-app/revoke/", match_edit.MatchCapabilityTokenRevokeView, "match_referee_app_revoke"
    ),
    route("referees/assign/", match_edit.MatchRefereeAssignView, "match_referee_assign"),
    route(
        "referees/<int:mr_pk>/remove/", match_edit.MatchRefereeRemoveView, "match_referee_remove"
    ),
    route("referees/<int:mr_pk>/pin/", match_edit.MatchRefereePinView, "match_referee_pin"),
    route("inspection/confirm/", match_edit.MatchInspectionConfirmView, "match_inspection_confirm"),
    route("result.json", results_entry.MatchResultJSONView, "match_result_json"),
    # GET on /confirm/ renders the confirmation, POST on /reopen/ performs it.
    route("reopen/", match_edit.MatchReopenView, "match_reopen"),
    route("reopen/confirm/", match_edit.MatchReopenView, "match_reopen_confirm"),
]

# The robot's modules: the soccer part of a robot's team page (the page itself is inspection:team).
robot_patterns = [
    route("modules/register/", inspection.RobotModuleRegisterView, "robot_module_register"),
    route("modules/attach/", inspection.RobotModuleAttachView, "robot_module_attach"),
    route(
        "modules/<int:module_pk>/detach/", inspection.RobotModuleDetachView, "robot_module_detach"
    ),
]

league_patterns = [
    route("stages/<int:pk>/schedule/", schedule.StageScheduleView, "stage_schedule"),
    route("stages/<int:pk>/rest-clashes/", rest_clashes.StageRestClashesView, "stage_rest_clashes"),
    route(
        "inspection/surplus-robots/",
        inspection.InspectionSurplusRobotsView,
        "inspection_surplus_robots",
    ),
    path("inspection/teams/<int:team_pk>/robots/<int:number>/", include(robot_patterns)),
    route("display/", display.LeagueNextMatchesView, "league_next_matches"),
    route("standings/", standings.LeagueStandingsView, "league_standings"),
    route("stages/<int:pk>/standings/", standings.StageStandingsView, "stage_standings"),
    route(
        "stages/<int:pk>/standings/override/", overall_results.PlaceOverrideView, "place_override"
    ),
    route(
        "stages/<int:pk>/standings/qualify-override/",
        overall_results.QualifyOverrideView,
        "qualify_override",
    ),
    route(
        "final-ranking/publish/", overall_results.FinalRankingPublishView, "final_ranking_publish"
    ),
    route(
        "award-ranking/gameplay-override/",
        award_ranking.AwardGameplayOverrideView,
        "award_ranking_gameplay_override",
    ),
    route("award-ranking/override/", award_ranking.AwardOverrideView, "award_ranking_override"),
    route("stages/<int:pk>/progress/", progress.StageProgressView, "stage_progress"),
    route("stages/<int:pk>/publish/", publish.StagePublishView, "stage_publish"),
    route("stages/<int:pk>/advance/", advance.AdvanceConfirmView, "advance_confirm"),
    route("stages/<int:pk>/advance/preview/", advance.AdvancePreviewView, "advance_preview"),
    route("stages/<int:pk>/advance/teams/", advance.AdvanceTeamsView, "advance_teams"),
    route("stages/<int:pk>/advance/seeding/", advance.AdvanceSeedingView, "advance_seeding"),
    route("stages/<int:pk>/advance/pairings/", advance.AdvancePairingsView, "advance_pairings"),
    route("stages/<int:pk>/advance/generate/", advance.AdvanceGenerateView, "advance_generate"),
    route("stages/<int:pk>/advance/placement/", advance.AdvancePlacementView, "advance_placement"),
    route("stages/<int:pk>/advance/report/", advance.AdvanceReportView, "advance_report"),
]

urlpatterns = [
    route("soccer/", SportOverviewView, "landing", sport=League.Type.SOCCER),
    route("soccer/ranking/", ranking_page.OverallView, "ranking_overall"),
    route("soccer/ranking/graph/", ScoringGraphListView, "ranking_graph", sport=League.Type.SOCCER),
    route(
        "soccer/ranking/graph/<int:league>/",
        ScoringGraphEditView,
        "ranking_graph_edit",
        sport=League.Type.SOCCER,
    ),
    route("soccer/ranking/matches/", ranking_page.MatchesView, "ranking_matches"),
    route(
        "soccer/ranking/documents/",
        DocumentsRankingView,
        "ranking_documents",
        sport=League.Type.SOCCER,
    ),
    route(
        "soccer/ranking/interviews/",
        InterviewsRankingView,
        "ranking_interviews",
        sport=League.Type.SOCCER,
    ),
    route("soccer/people/", SoccerPeopleListView, "people"),
    route("referees/plan/", refplan.RefereePlanView, "referee_plan"),
    route("referees/plan/<int:draft_pk>/", refplan.RefereePlanPreviewView, "referee_plan_preview"),
    route(
        "referees/plan/<int:draft_pk>/apply/", refplan.RefereePlanApplyView, "referee_plan_apply"
    ),
    route("display/", display.NextMatchesView, "next_matches"),
    route("schedule/", public_schedule.ScheduleView, "schedule"),
    route("matches/enter/", results_entry.MatchResultsEntryView, "results_entry"),
    path("matches/<int:number>/", include(match_patterns)),
    # The popup looks a match up by whatever was typed: a number or an old code.
    route("matches/by/<str:ref>/entry-row/", results_entry.MatchEntryRowView, "match_entry_row"),
    # A stage-local code (/matches/SE%232%3A07/...) redirects to the number form. A number is all
    # digits, so these come after ``matches/<int:number>/``.
    route("matches/<str:code>/", match_edit.LegacyMatchCodeRedirectView, "match_code_redirect"),
    route(
        "matches/<str:code>/<path:rest>",
        match_edit.LegacyMatchCodeRedirectView,
        "match_code_redirect_path",
    ),
    route("enter-result/", JumpView, "dashboard_jump_to_match"),
    path("leagues/<str:abbrev>/", include(league_patterns)),
    route("modules/", inspection.ModuleRegistryView, "modules"),
    route("modules/<int:pk>/edit/", inspection.ModuleEditView, "module_edit"),
    route("modules/<int:pk>/delete/", inspection.ModuleDeleteView, "module_delete"),
]
