"""Rescue URLs: ``urlpatterns``, mounted under ``/t/<slug:slug>/`` beside
``core.tournament_urls`` and ``soccer.urls``, and ``NAMESPACES`` without a tournament."""

from core.models import League
from core.views.locations import OldFieldsPageView
from core.views.people import RescuePeopleListView
from core.views.sport import SportOverviewView
from core.web.routes import route
from documents.graphs.tab import ScoringGraphEditView, ScoringGraphListView
from documents.ranking_page import DocumentsRankingView
from interviews.ranking_page import InterviewsRankingView
from rescue import ranking_page, run_page
from rescue.elements import views as element_views
from rescue.judge import simulation as judge_simulation
from rescue.judge import views as judge_views
from rescue.maps.tile_library import stage_views as tile_views
from rescue.maps.tile_library import views as tile_library_views
from rescue.public import views as public_views
from rescue.rules import views as rules_views
from rescue.views import map_check, map_targets
from rescue.views import maps as map_views
from rescue.views import ranking as ranking_views
from rescue.views import runs as run_views
from rescue.views import schedule as schedule_views
from rescue.views import setup as setup_views
from rescue.views import technical_challenge as technical_challenge_views

app_name = "rescue"

# The pages of one stage, under two prefixes.
_STAGE = "leagues/<str:abbrev>/stages/<int:pk>/rescue/"
_MAP = _STAGE + "maps/<int:map_pk>/"
_RESCUE_STAGE = "leagues/<str:abbrev>/rescue/stages/<int:pk>/"

urlpatterns = [
    route("rescue/", SportOverviewView, "landing", sport=League.Type.RESCUE),
    route("rescue/ranking/", ranking_page.OverallView, "ranking_overall"),
    route("rescue/ranking/graph/", ScoringGraphListView, "ranking_graph", sport=League.Type.RESCUE),
    route(
        "rescue/ranking/graph/<int:league>/",
        ScoringGraphEditView,
        "ranking_graph_edit",
        sport=League.Type.RESCUE,
    ),
    route("rescue/ranking/runs/", ranking_page.RunsView, "ranking_runs"),
    route(
        "rescue/ranking/documents/",
        DocumentsRankingView,
        "ranking_documents",
        sport=League.Type.RESCUE,
    ),
    route(
        "rescue/ranking/interviews/",
        InterviewsRankingView,
        "ranking_interviews",
        sport=League.Type.RESCUE,
    ),
    route("rescue/people/", RescuePeopleListView, "people"),
    # The old rescue Fields page: the Fields & rooms page showing the rescue fields.
    route("rescue/fields/", OldFieldsPageView, "fields_old", sport="rescue"),
    route(
        "leagues/<str:abbrev>/rescue/stages/new/", setup_views.RescueStageCreateView, "stage_create"
    ),
    route(_STAGE, setup_views.RescueStageLandingView, "stage"),
    route(_STAGE + "status/", setup_views.RescueStageStatusView, "stage_status"),
    route(_STAGE + "maps/", map_views.RescueMapListView, "stage_maps"),
    route(_MAP + "check/", map_check.RescueMapCheckView, "stage_map_check"),
    route(_MAP + "check/ticks/", map_check.RescueMapCheckTickView, "stage_map_check_tick"),
    route(_MAP + "check/ready/", map_check.RescueMapReadyView, "stage_map_ready"),
    route(_MAP + "edit/", map_views.RescueMapEditorView, "stage_map_editor"),
    route(_MAP + "delete/", map_views.RescueMapDeleteView, "stage_map_delete"),
    route(_MAP + "export/", map_views.RescueMapExportView, "stage_map_export"),
    route(_MAP + "png/", map_views.RescueMapPngView, "stage_map_png"),
    route(_MAP + "targets/pdf/", map_targets.RescueMapTargetsPdfView, "stage_map_targets_pdf"),
    route(_MAP + "import/", map_views.RescueMapImportView, "stage_map_import"),
    route(_MAP + "tiles/", tile_views.StageTilesView, "map_tiles"),
    route(_MAP + "tiles/pdf/", tile_views.StageTilesPdfView, "map_tiles_pdf"),
    route(_MAP + "tiles/new/", tile_views.StageTileEditView, "map_tile_new"),
    route(_MAP + "tiles/preview/", tile_views.StageTilePreviewView, "map_tile_preview"),
    route(_MAP + "tiles/<int:tile>/", tile_views.StageTileEditView, "map_tile_edit"),
    route(_STAGE + "runs/", schedule_views.RescueRunsView, "stage_runs"),
    route(_STAGE + "runs/<int:run_pk>/edit/", run_views.RescueRunEditView, "stage_run_edit"),
    route(
        _STAGE + "runs/<int:run_pk>/review-note/",
        run_views.RunNoteReviewView,
        "stage_run_note_review",
    ),
    route(_STAGE + "ranking/", ranking_views.RescueRankingView, "stage_ranking"),
    route(_STAGE + "runs/<int:run_pk>/", run_page.RescueRunView, "stage_run"),
    route(_STAGE + "ranking/print/", ranking_views.RescueRankingPrintView, "stage_ranking_print"),
    route(
        _STAGE + "technical-challenge/",
        technical_challenge_views.RescueTechnicalChallengeScoreView,
        "stage_technical_challenge",
    ),
    route(
        _RESCUE_STAGE + "maps/<int:map_pk>/save-as/",
        map_views.RescueMapSaveAsView,
        "stage_map_save_as",
    ),
    route(_RESCUE_STAGE + "maps/pdf/", map_views.RescueStageMapsPdfView, "stage_maps_pdf"),
    route(
        _RESCUE_STAGE + "runs/<int:run_pk>/inspection/confirm/",
        run_views.RescueRunInspectionConfirmView,
        "stage_run_inspection_confirm",
    ),
    route(
        _RESCUE_STAGE + "runs/<int:run_pk>/judge/",
        judge_views.RescueRunJudgeLineView,
        "stage_run_judge_line",
    ),
    route(
        _RESCUE_STAGE + "runs/<int:run_pk>/judge-sim/",
        judge_simulation.RescueSimulationJudgeView,
        "stage_run_judge_simulation",
    ),
    route(
        _RESCUE_STAGE + "runs/<int:run_pk>/judge-maze/",
        judge_views.RescueRunJudgeMazeView,
        "stage_run_judge_maze",
    ),
    route(_RESCUE_STAGE + "rules/<int:rule_set>/", rules_views.RuleSetEditView, "rule_set_edit"),
    route(_RESCUE_STAGE + "rules/", rules_views.StageRulesView, "stage_rules"),
    route(_RESCUE_STAGE + "rules/rescore/", rules_views.StageRescoreView, "stage_rescore"),
    route(_MAP + "element-types/", element_views.StageElementTypesView, "stage_map_element_types"),
    route(
        _MAP + "element-types/new/",
        element_views.StageElementTypeEditView,
        "stage_map_element_type_new",
    ),
    route(
        _MAP + "element-types/<int:element>/",
        element_views.StageElementTypeEditView,
        "stage_map_element_type_edit",
    ),
]

#: Namespace -> patterns without a tournament, mounted at the site root (``rcj_scoreboard.urls``):
#: the site libraries (site admins) and the public map builders (no login, nothing stored).
NAMESPACES = {
    "rescue_rules": [
        route("rescue-rule-sets/", rules_views.LibraryView, "library"),
        route("rescue-rule-sets/<int:pk>/", rules_views.LibraryEditView, "library_edit"),
        route(
            "rescue-rule-sets/<int:pk>/copy/", rules_views.LibraryCopyRuleSetView, "library_copy"
        ),
    ],
    "rescue_tiles": [
        route("rescue-line-tiles/", tile_library_views.TileLibraryView, "library"),
        route("rescue-line-tiles/pdf/", tile_library_views.TileSetPdfView, "library_pdf"),
        route("rescue-line-tiles/new/", tile_library_views.DesignNewView, "library_new"),
        route(
            "rescue-line-tiles/preview/", tile_library_views.DesignPreviewView, "library_preview"
        ),
        route("rescue-line-tiles/<int:pk>/", tile_library_views.DesignEditView, "library_edit"),
        route(
            "rescue-line-tiles/<int:pk>/copy/", tile_library_views.DesignCopyView, "library_copy"
        ),
    ],
    "rescue_elements": [
        route("rescue-element-types/", element_views.LibraryView, "library"),
        route(
            "rescue-element-types/new/<str:league>/", element_views.LibraryEditView, "library_new"
        ),
        route("rescue-element-types/<int:pk>/", element_views.LibraryEditView, "library_edit"),
        route(
            "rescue-element-types/<int:pk>/copy/", element_views.LibraryCopyTypeView, "library_copy"
        ),
    ],
    "rescue_public": [
        route("service/", public_views.HomeView, "home"),
        route("service/line/", public_views.BuilderView, "line", kind="line"),
        route("service/maze/", public_views.BuilderView, "maze", kind="maze"),
        route("service/cards/", public_views.CardsView, "cards"),
        route("service/check/", public_views.CheckView, "check"),
        route("service/png/", public_views.PngView, "png"),
        route("service/targets-pdf/", public_views.TargetsPdfView, "targets_pdf"),
    ],
}
