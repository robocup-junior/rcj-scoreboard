"""Tournament-scoped Rescue HTML URLs.

Mounted under ``/t/<slug:slug>/`` beside ``core.tournament_urls`` and
``soccer.urls``.
"""

from django.urls import path

from core.models import League
from core.views.locations import OldFieldsPageView
from core.views.sport import SportOverviewView
from core.views.volunteer import RescueVolunteerListView
from rescue import (
    judging_line,
    judging_maze,
    judging_simulation,
    ranking_page,
    run_page,
    technical_challenge,
    views,
)

app_name = "rescue"

urlpatterns = [
    path("rescue/", SportOverviewView.as_view(sport=League.Type.RESCUE), name="landing"),
    path("rescue/ranking/", ranking_page.OverallView.as_view(), name="ranking_overall"),
    path("rescue/ranking/runs/", ranking_page.RunsView.as_view(), name="ranking_runs"),
    path(
        "rescue/ranking/documents/", ranking_page.DocumentsView.as_view(), name="ranking_documents"
    ),
    path(
        "rescue/ranking/interviews/",
        ranking_page.InterviewsView.as_view(),
        name="ranking_interviews",
    ),
    path("rescue/rounds/", views.RescueRoundListView.as_view(), name="rounds"),
    path(
        "rescue/volunteers/",
        RescueVolunteerListView.as_view(),
        name="volunteers",
    ),
    path(
        "rescue/rounds/<int:pk>/delete/",
        views.RescueRoundDeleteView.as_view(),
        name="round_delete",
    ),
    # The old rescue Fields page: the Fields & rooms page showing the rescue fields.
    path("rescue/fields/", OldFieldsPageView.as_view(sport="rescue"), name="fields_old"),
    path(
        "leagues/<str:abbrev>/rescue/",
        views.RescueLeagueLandingView.as_view(),
        name="league",
    ),
    path(
        "leagues/<str:abbrev>/rescue/stages/new/",
        views.RescueStageCreateView.as_view(),
        name="stage_create",
    ),
    path(
        "leagues/<str:abbrev>/stages/<int:pk>/rescue/",
        views.RescueStageLandingView.as_view(),
        name="stage",
    ),
    path(
        "leagues/<str:abbrev>/stages/<int:pk>/rescue/maps/",
        views.RescueMapListView.as_view(),
        name="stage_maps",
    ),
    path(
        "leagues/<str:abbrev>/stages/<int:pk>/rescue/maps/<int:map_pk>/edit/",
        views.RescueMapEditorView.as_view(),
        name="stage_map_editor",
    ),
    path(
        "leagues/<str:abbrev>/stages/<int:pk>/rescue/maps/<int:map_pk>/delete/",
        views.RescueMapDeleteView.as_view(),
        name="stage_map_delete",
    ),
    path(
        "leagues/<str:abbrev>/stages/<int:pk>/rescue/maps/<int:map_pk>/export/",
        views.RescueMapExportView.as_view(),
        name="stage_map_export",
    ),
    path(
        "leagues/<str:abbrev>/stages/<int:pk>/rescue/maps/<int:map_pk>/import/",
        views.RescueMapImportView.as_view(),
        name="stage_map_import",
    ),
    path(
        "leagues/<str:abbrev>/stages/<int:pk>/rescue/schedule/",
        views.RescueScheduleView.as_view(),
        name="stage_schedule",
    ),
    path(
        "leagues/<str:abbrev>/stages/<int:pk>/rescue/runs/",
        views.RescueRunOverviewView.as_view(),
        name="stage_runs",
    ),
    path(
        "leagues/<str:abbrev>/stages/<int:pk>/rescue/runs/<int:run_pk>/edit/",
        views.RescueRunEditView.as_view(),
        name="stage_run_edit",
    ),
    path(
        "leagues/<str:abbrev>/stages/<int:pk>/rescue/ranking/",
        views.RescueRankingView.as_view(),
        name="stage_ranking",
    ),
    path(
        "leagues/<str:abbrev>/stages/<int:pk>/rescue/runs/<int:run_pk>/",
        run_page.RescueRunView.as_view(),
        name="stage_run",
    ),
    path(
        "leagues/<str:abbrev>/stages/<int:pk>/rescue/ranking/print/",
        views.RescueRankingPrintView.as_view(),
        name="stage_ranking_print",
    ),
    path(
        "leagues/<str:abbrev>/stages/<int:pk>/rescue/technical-challenge/",
        technical_challenge.RescueTechnicalChallengeScoreView.as_view(),
        name="stage_technical_challenge",
    ),
    path(
        "leagues/<str:abbrev>/rescue/stages/<int:pk>/maps/<int:map_pk>/save-as/",
        views.RescueMapSaveAsView.as_view(),
        name="stage_map_save_as",
    ),
    path(
        "leagues/<str:abbrev>/rescue/stages/<int:pk>/maps/pdf/",
        views.RescueStageMapsPdfView.as_view(),
        name="stage_maps_pdf",
    ),
    path(
        "leagues/<str:abbrev>/rescue/stages/<int:pk>/runs/<int:run_pk>/inspection/confirm/",
        views.RescueRunInspectionConfirmView.as_view(),
        name="stage_run_inspection_confirm",
    ),
    path(
        "leagues/<str:abbrev>/rescue/stages/<int:pk>/runs/<int:run_pk>/judge/",
        judging_line.RescueRunJudgeLineView.as_view(),
        name="stage_run_judge_line",
    ),
    path(
        "leagues/<str:abbrev>/rescue/stages/<int:pk>/runs/<int:run_pk>/judge-sim/",
        judging_simulation.RescueSimulationJudgeView.as_view(),
        name="stage_run_judge_simulation",
    ),
    path(
        "leagues/<str:abbrev>/rescue/stages/<int:pk>/runs/<int:run_pk>/judge-maze/",
        judging_maze.RescueRunJudgeMazeView.as_view(),
        name="stage_run_judge_maze",
    ),
]
