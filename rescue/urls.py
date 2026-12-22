"""Tournament-scoped Rescue HTML URLs.

Mounted under ``/t/<slug:slug>/`` beside ``core.tournament_urls`` and
``soccer.urls``.
"""

from django.urls import path

from core.models import League
from core.views.locations import OldFieldsPageView
from core.views.people import RescuePeopleListView
from core.views.sport import SportOverviewView
from rescue import (
    judging_simulation,
    ranking_page,
    run_page,
    technical_challenge,
)
from rescue.elements import views as element_views
from rescue.judge import api as judge_api
from rescue.judge import designer_views
from rescue.judge import pages as judge_pages
from rescue.judge.reopen import RescueRunReopenView
from rescue.maps.tile_library import stage_views as tile_views
from rescue.rules import views as rules_views
from rescue.views import map_check, map_targets
from rescue.views import maps as map_views
from rescue.views import ranking as ranking_views
from rescue.views import runs as run_views
from rescue.views import schedule as schedule_views
from rescue.views import setup as setup_views

app_name = "rescue"

urlpatterns = [
    path("rescue/", SportOverviewView.as_view(sport=League.Type.RESCUE), name="landing"),
    path("rescue/ranking/", ranking_page.OverallView.as_view(), name="ranking_overall"),
    path("rescue/ranking/graph/", ranking_page.GraphView.as_view(), name="ranking_graph"),
    path(
        "rescue/ranking/graph/<int:league>/",
        ranking_page.GraphEditView.as_view(),
        name="ranking_graph_edit",
    ),
    path("rescue/ranking/runs/", ranking_page.RunsView.as_view(), name="ranking_runs"),
    path(
        "rescue/ranking/documents/", ranking_page.DocumentsView.as_view(), name="ranking_documents"
    ),
    path(
        "rescue/ranking/interviews/",
        ranking_page.InterviewsView.as_view(),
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
        technical_challenge.RescueTechnicalChallengeScoreView.as_view(),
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
        judge_pages.JudgeEntryView.as_view(),
        name="stage_run_judge",
    ),
    path(
        "leagues/<str:abbrev>/rescue/stages/<int:pk>/runs/<int:run_pk>/judge-sim/",
        judging_simulation.RescueSimulationJudgeView.as_view(),
        name="stage_run_judge_simulation",
    ),
    path(
        "leagues/<str:abbrev>/rescue/stages/<int:pk>/runs/<int:run_pk>/judge-maze/",
        judge_pages.JudgeEntryView.as_view(),
        name="stage_run_judge_maze",
    ),
    path(
        "leagues/<str:abbrev>/rescue/stages/<int:pk>/runs/<int:run_pk>/judge/start/",
        judge_pages.JudgeStartView.as_view(),
        name="stage_run_judge_start",
    ),
    path(
        "leagues/<str:abbrev>/rescue/stages/<int:pk>/runs/<int:run_pk>/judge/scoring/",
        judge_pages.JudgeScoringView.as_view(),
        name="stage_run_judge_scoring",
    ),
    path(
        "leagues/<str:abbrev>/rescue/stages/<int:pk>/runs/<int:run_pk>/judge/review/",
        judge_pages.JudgeReviewView.as_view(),
        name="stage_run_judge_review",
    ),
    path(
        "leagues/<str:abbrev>/rescue/stages/<int:pk>/runs/<int:run_pk>/judge/map.png",
        judge_pages.JudgeMapPngView.as_view(),
        name="stage_run_judge_map_png",
    ),
    path(
        "leagues/<str:abbrev>/rescue/stages/<int:pk>/runs/<int:run_pk>/judge/team-photo/",
        judge_pages.JudgePhotoView.as_view(),
        name="stage_run_judge_team_photo",
    ),
    path(
        "leagues/<str:abbrev>/rescue/stages/<int:pk>/runs/<int:run_pk>/judge/robot-photo/",
        judge_pages.JudgeRobotPhotoView.as_view(),
        name="stage_run_judge_robot_photo",
    ),
    path(
        "leagues/<str:abbrev>/rescue/stages/<int:pk>/runs/<int:run_pk>/judge/draft/",
        judge_api.JudgeDraftView.as_view(),
        name="stage_run_judge_draft",
    ),
    path(
        "leagues/<str:abbrev>/rescue/stages/<int:pk>/runs/<int:run_pk>/judge/preview/",
        judge_api.JudgePreviewView.as_view(),
        name="stage_run_judge_preview",
    ),
    path(
        "leagues/<str:abbrev>/rescue/stages/<int:pk>/runs/<int:run_pk>/judge/advance/",
        judge_api.JudgeAdvanceView.as_view(),
        name="stage_run_judge_advance",
    ),
    path(
        "leagues/<str:abbrev>/rescue/stages/<int:pk>/runs/<int:run_pk>/judge/no-show/",
        judge_api.JudgeNoShowView.as_view(),
        name="stage_run_judge_no_show",
    ),
    path(
        "leagues/<str:abbrev>/rescue/stages/<int:pk>/runs/<int:run_pk>/judge/sign/",
        judge_api.JudgeSignView.as_view(),
        name="stage_run_judge_sign",
    ),
    path(
        "leagues/<str:abbrev>/rescue/stages/<int:pk>/runs/<int:run_pk>/judge/unsign-captain/",
        judge_api.JudgeUnsignCaptainView.as_view(),
        name="stage_run_judge_unsign_captain",
    ),
    path(
        "leagues/<str:abbrev>/rescue/stages/<int:pk>/runs/<int:run_pk>/judge/submit/",
        judge_api.JudgeSubmitView.as_view(),
        name="stage_run_judge_submit",
    ),
    path(
        "leagues/<str:abbrev>/stages/<int:pk>/rescue/runs/<int:run_pk>/reopen/",
        RescueRunReopenView.as_view(),
        name="stage_run_reopen",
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
        "leagues/<str:abbrev>/rescue/stages/<int:pk>/judge-screen/",
        designer_views.StageJudgeScreenView.as_view(),
        name="stage_judge_screen",
    ),
    path(
        "leagues/<str:abbrev>/rescue/stages/<int:pk>/judge-screen/data/",
        designer_views.StageJudgeScreenDataView.as_view(),
        name="stage_judge_screen_data",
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
