"""Rescue URLs: ``urlpatterns``, mounted under ``/t/<slug:slug>/`` beside
``core.tournament_urls`` and ``soccer.urls``, and ``NAMESPACES`` without a tournament."""

from django.urls import path

from core.models import League
from core.views.locations import OldFieldsPageView
from core.views.people import RescuePeopleListView
from core.views.sport import SportOverviewView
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

urlpatterns = [
    path("rescue/", SportOverviewView.as_view(sport=League.Type.RESCUE), name="landing"),
    path("rescue/ranking/", ranking_page.OverallView.as_view(), name="ranking_overall"),
    path(
        "rescue/ranking/graph/",
        ScoringGraphListView.as_view(sport=League.Type.RESCUE),
        name="ranking_graph",
    ),
    path(
        "rescue/ranking/graph/<int:league>/",
        ScoringGraphEditView.as_view(sport=League.Type.RESCUE),
        name="ranking_graph_edit",
    ),
    path("rescue/ranking/runs/", ranking_page.RunsView.as_view(), name="ranking_runs"),
    path(
        "rescue/ranking/documents/",
        DocumentsRankingView.as_view(sport=League.Type.RESCUE),
        name="ranking_documents",
    ),
    path(
        "rescue/ranking/interviews/",
        InterviewsRankingView.as_view(sport=League.Type.RESCUE),
        name="ranking_interviews",
    ),
    path(
        "rescue/people/",
        RescuePeopleListView.as_view(),
        name="people",
    ),
    # The old rescue Fields page: the Fields & rooms page showing the rescue fields.
    path("rescue/fields/", OldFieldsPageView.as_view(sport="rescue"), name="fields_old"),
    path(
        "leagues/<str:abbrev>/rescue/stages/new/",
        setup_views.RescueStageCreateView.as_view(),
        name="stage_create",
    ),
    path(
        "leagues/<str:abbrev>/stages/<int:pk>/rescue/",
        setup_views.RescueStageLandingView.as_view(),
        name="stage",
    ),
    path(
        "leagues/<str:abbrev>/stages/<int:pk>/rescue/status/",
        setup_views.RescueStageStatusView.as_view(),
        name="stage_status",
    ),
    path(
        "leagues/<str:abbrev>/stages/<int:pk>/rescue/maps/",
        map_views.RescueMapListView.as_view(),
        name="stage_maps",
    ),
    path(
        "leagues/<str:abbrev>/stages/<int:pk>/rescue/maps/<int:map_pk>/check/",
        map_check.RescueMapCheckView.as_view(),
        name="stage_map_check",
    ),
    path(
        "leagues/<str:abbrev>/stages/<int:pk>/rescue/maps/<int:map_pk>/check/ticks/",
        map_check.RescueMapCheckTickView.as_view(),
        name="stage_map_check_tick",
    ),
    path(
        "leagues/<str:abbrev>/stages/<int:pk>/rescue/maps/<int:map_pk>/check/ready/",
        map_check.RescueMapReadyView.as_view(),
        name="stage_map_ready",
    ),
    path(
        "leagues/<str:abbrev>/stages/<int:pk>/rescue/maps/<int:map_pk>/edit/",
        map_views.RescueMapEditorView.as_view(),
        name="stage_map_editor",
    ),
    path(
        "leagues/<str:abbrev>/stages/<int:pk>/rescue/maps/<int:map_pk>/delete/",
        map_views.RescueMapDeleteView.as_view(),
        name="stage_map_delete",
    ),
    path(
        "leagues/<str:abbrev>/stages/<int:pk>/rescue/maps/<int:map_pk>/export/",
        map_views.RescueMapExportView.as_view(),
        name="stage_map_export",
    ),
    path(
        "leagues/<str:abbrev>/stages/<int:pk>/rescue/maps/<int:map_pk>/png/",
        map_views.RescueMapPngView.as_view(),
        name="stage_map_png",
    ),
    path(
        "leagues/<str:abbrev>/stages/<int:pk>/rescue/maps/<int:map_pk>/targets/pdf/",
        map_targets.RescueMapTargetsPdfView.as_view(),
        name="stage_map_targets_pdf",
    ),
    path(
        "leagues/<str:abbrev>/stages/<int:pk>/rescue/maps/<int:map_pk>/import/",
        map_views.RescueMapImportView.as_view(),
        name="stage_map_import",
    ),
    path(
        "leagues/<str:abbrev>/stages/<int:pk>/rescue/maps/<int:map_pk>/tiles/",
        tile_views.StageTilesView.as_view(),
        name="map_tiles",
    ),
    path(
        "leagues/<str:abbrev>/stages/<int:pk>/rescue/maps/<int:map_pk>/tiles/pdf/",
        tile_views.StageTilesPdfView.as_view(),
        name="map_tiles_pdf",
    ),
    path(
        "leagues/<str:abbrev>/stages/<int:pk>/rescue/maps/<int:map_pk>/tiles/new/",
        tile_views.StageTileEditView.as_view(),
        name="map_tile_new",
    ),
    path(
        "leagues/<str:abbrev>/stages/<int:pk>/rescue/maps/<int:map_pk>/tiles/preview/",
        tile_views.StageTilePreviewView.as_view(),
        name="map_tile_preview",
    ),
    path(
        "leagues/<str:abbrev>/stages/<int:pk>/rescue/maps/<int:map_pk>/tiles/<int:tile>/",
        tile_views.StageTileEditView.as_view(),
        name="map_tile_edit",
    ),
    path(
        "leagues/<str:abbrev>/stages/<int:pk>/rescue/runs/",
        schedule_views.RescueRunsView.as_view(),
        name="stage_runs",
    ),
    path(
        "leagues/<str:abbrev>/stages/<int:pk>/rescue/runs/<int:run_pk>/edit/",
        run_views.RescueRunEditView.as_view(),
        name="stage_run_edit",
    ),
    path(
        "leagues/<str:abbrev>/stages/<int:pk>/rescue/runs/<int:run_pk>/review-note/",
        run_views.RunNoteReviewView.as_view(),
        name="stage_run_note_review",
    ),
    path(
        "leagues/<str:abbrev>/stages/<int:pk>/rescue/ranking/",
        ranking_views.RescueRankingView.as_view(),
        name="stage_ranking",
    ),
    path(
        "leagues/<str:abbrev>/stages/<int:pk>/rescue/runs/<int:run_pk>/",
        run_page.RescueRunView.as_view(),
        name="stage_run",
    ),
    path(
        "leagues/<str:abbrev>/stages/<int:pk>/rescue/ranking/print/",
        ranking_views.RescueRankingPrintView.as_view(),
        name="stage_ranking_print",
    ),
    path(
        "leagues/<str:abbrev>/stages/<int:pk>/rescue/technical-challenge/",
        technical_challenge_views.RescueTechnicalChallengeScoreView.as_view(),
        name="stage_technical_challenge",
    ),
    path(
        "leagues/<str:abbrev>/rescue/stages/<int:pk>/maps/<int:map_pk>/save-as/",
        map_views.RescueMapSaveAsView.as_view(),
        name="stage_map_save_as",
    ),
    path(
        "leagues/<str:abbrev>/rescue/stages/<int:pk>/maps/pdf/",
        map_views.RescueStageMapsPdfView.as_view(),
        name="stage_maps_pdf",
    ),
    path(
        "leagues/<str:abbrev>/rescue/stages/<int:pk>/runs/<int:run_pk>/inspection/confirm/",
        run_views.RescueRunInspectionConfirmView.as_view(),
        name="stage_run_inspection_confirm",
    ),
    path(
        "leagues/<str:abbrev>/rescue/stages/<int:pk>/runs/<int:run_pk>/judge/",
        judge_views.RescueRunJudgeLineView.as_view(),
        name="stage_run_judge_line",
    ),
    path(
        "leagues/<str:abbrev>/rescue/stages/<int:pk>/runs/<int:run_pk>/judge-sim/",
        judge_simulation.RescueSimulationJudgeView.as_view(),
        name="stage_run_judge_simulation",
    ),
    path(
        "leagues/<str:abbrev>/rescue/stages/<int:pk>/runs/<int:run_pk>/judge-maze/",
        judge_views.RescueRunJudgeMazeView.as_view(),
        name="stage_run_judge_maze",
    ),
    path(
        "leagues/<str:abbrev>/rescue/stages/<int:pk>/rules/<int:rule_set>/",
        rules_views.RuleSetEditView.as_view(),
        name="rule_set_edit",
    ),
    path(
        "leagues/<str:abbrev>/rescue/stages/<int:pk>/rules/",
        rules_views.StageRulesView.as_view(),
        name="stage_rules",
    ),
    path(
        "leagues/<str:abbrev>/rescue/stages/<int:pk>/rules/rescore/",
        rules_views.StageRescoreView.as_view(),
        name="stage_rescore",
    ),
    path(
        "leagues/<str:abbrev>/stages/<int:pk>/rescue/maps/<int:map_pk>/element-types/",
        element_views.StageElementTypesView.as_view(),
        name="stage_map_element_types",
    ),
    path(
        "leagues/<str:abbrev>/stages/<int:pk>/rescue/maps/<int:map_pk>/element-types/new/",
        element_views.StageElementTypeEditView.as_view(),
        name="stage_map_element_type_new",
    ),
    path(
        "leagues/<str:abbrev>/stages/<int:pk>/rescue/maps/<int:map_pk>/element-types/<int:element>/",
        element_views.StageElementTypeEditView.as_view(),
        name="stage_map_element_type_edit",
    ),
]

#: Namespace -> patterns without a tournament, mounted at the site root (``rcj_scoreboard.urls``):
#: the site libraries (site admins) and the public map builders (no login, nothing stored).
NAMESPACES = {
    "rescue_rules": [
        path("rescue-rule-sets/", rules_views.LibraryView.as_view(), name="library"),
        path(
            "rescue-rule-sets/<int:pk>/", rules_views.LibraryEditView.as_view(), name="library_edit"
        ),
        path(
            "rescue-rule-sets/<int:pk>/copy/",
            rules_views.LibraryCopyRuleSetView.as_view(),
            name="library_copy",
        ),
    ],
    "rescue_tiles": [
        path("rescue-line-tiles/", tile_library_views.TileLibraryView.as_view(), name="library"),
        path(
            "rescue-line-tiles/pdf/",
            tile_library_views.TileSetPdfView.as_view(),
            name="library_pdf",
        ),
        path(
            "rescue-line-tiles/new/", tile_library_views.DesignNewView.as_view(), name="library_new"
        ),
        path(
            "rescue-line-tiles/preview/",
            tile_library_views.DesignPreviewView.as_view(),
            name="library_preview",
        ),
        path(
            "rescue-line-tiles/<int:pk>/",
            tile_library_views.DesignEditView.as_view(),
            name="library_edit",
        ),
        path(
            "rescue-line-tiles/<int:pk>/copy/",
            tile_library_views.DesignCopyView.as_view(),
            name="library_copy",
        ),
    ],
    "rescue_elements": [
        path("rescue-element-types/", element_views.LibraryView.as_view(), name="library"),
        path(
            "rescue-element-types/new/<str:league>/",
            element_views.LibraryEditView.as_view(),
            name="library_new",
        ),
        path(
            "rescue-element-types/<int:pk>/",
            element_views.LibraryEditView.as_view(),
            name="library_edit",
        ),
        path(
            "rescue-element-types/<int:pk>/copy/",
            element_views.LibraryCopyTypeView.as_view(),
            name="library_copy",
        ),
    ],
    "rescue_public": [
        path("service/", public_views.HomeView.as_view(), name="home"),
        path("service/line/", public_views.BuilderView.as_view(kind="line"), name="line"),
        path("service/maze/", public_views.BuilderView.as_view(kind="maze"), name="maze"),
        path("service/cards/", public_views.CardsView.as_view(), name="cards"),
        path("service/check/", public_views.CheckView.as_view(), name="check"),
        path("service/png/", public_views.PngView.as_view(), name="png"),
        path("service/targets-pdf/", public_views.TargetsPdfView.as_view(), name="targets_pdf"),
    ],
}
