"""Tournament-scoped team materials URLs (#402), mounted under ``/t/<slug:slug>/``.

The soccer side of the document system (``rescue.documents``): TDP, poster, video and
engineering journal per league. Rescue keeps its own ``rescue:`` names."""

from django.urls import path

from rescue import cabinet, documents, materials, portal, review, submissions

app_name = "materials"

urlpatterns = [
    path("materials/", materials.MaterialsHubView.as_view(), name="hub"),
    path("materials/submissions/", submissions.SubmissionsView.as_view(), name="submissions"),
    path("materials/cabinet/", cabinet.SoccerCabinetBrowseView.as_view(), name="cabinet_browse"),
    path(
        "leagues/<str:abbrev>/materials/<int:pk>/",
        materials.MaterialConfigView.as_view(),
        name="config",
    ),
    path(
        "leagues/<str:abbrev>/materials/<int:pk>/files/",
        materials.MaterialItemFilesView.as_view(),
        name="item_files",
    ),
    path(
        "leagues/<str:abbrev>/materials/<int:pk>/delete/",
        materials.MaterialDeleteView.as_view(),
        name="delete",
    ),
    # An item for everyone or for all soccer teams has no league in its URL (P-M3).
    path(
        "materials/items/<int:pk>/",
        materials.MaterialConfigView.as_view(),
        name="config_wide",
    ),
    path(
        "materials/items/<int:pk>/files/",
        materials.MaterialItemFilesView.as_view(),
        name="item_files_wide",
    ),
    path(
        "materials/items/<int:pk>/delete/",
        materials.MaterialDeleteView.as_view(),
        name="delete_wide",
    ),
    path(
        "materials/items/<int:pk>/results/",
        materials.MaterialResultsView.as_view(),
        name="results",
    ),
    path(
        "materials/import-teams/",
        materials.ImportTeamsView.as_view(),
        name="import_teams",
    ),
    path("materials/mail-texts/", materials.MaterialsMailTextsView.as_view(), name="mail_texts"),
    path("materials/reviewers/", materials.MaterialsReviewersView.as_view(), name="reviewers"),
    path(
        "materials/use-standard-items/",
        materials.UseStandardItemsView.as_view(),
        name="use_standard",
    ),
    path(
        "leagues/<str:abbrev>/materials/<int:pk>/reset/",
        materials.MaterialResetView.as_view(),
        name="reset_item",
    ),
    path(
        "materials/my-reviews/",
        materials.MaterialsMyReviewsView.as_view(),
        name="my_reviews",
    ),
    path(
        "leagues/<str:abbrev>/materials/<int:item>/review-config/",
        review.RescueReviewConfigView.as_view(),
        name="review_config",
    ),
    path(
        "leagues/<str:abbrev>/materials/<int:item>/review-assignments/",
        review.RescueReviewAssignmentView.as_view(),
        name="review_assignments",
    ),
    path(
        "leagues/<str:abbrev>/materials/<int:item>/review-status/",
        review.RescueReviewStatusView.as_view(),
        name="review_status",
    ),
    path(
        "leagues/<str:abbrev>/materials/<int:item>/review/",
        review.RescueDocumentReviewQueueView.as_view(),
        name="review_queue",
    ),
    path(
        "leagues/<str:abbrev>/materials/<int:item>/review/<int:team_pk>/",
        review.RescueDocumentReviewFormView.as_view(),
        name="review_team",
    ),
    path(
        "leagues/<str:abbrev>/materials/<int:item>/review/<int:team_pk>/files/<int:file_pk>/",
        review.RescueDocumentFileServeView.as_view(),
        name="review_file",
    ),
    # The team portal for every sport. Rescue's own ``rescue/team/...`` links keep working.
    path(
        "team-portal-access/<int:team_pk>/create/",
        portal.SoccerTeamPortalCreateView.as_view(),
        name="team_portal_create",
    ),
    path(
        "team/<int:team_pk>/<str:token>/",
        portal.TeamPortalHomeView.as_view(),
        name="team_portal_home",
    ),
    path(
        "team/<int:team_pk>/<str:token>/calendar/",
        portal.TeamPortalCalendarView.as_view(),
        name="team_portal_calendar",
    ),
    path(
        "team/<int:team_pk>/<str:token>/materials/<int:item>/",
        documents.RescueDocumentFormView.as_view(),
        name="team_material",
    ),
    path(
        "team/<int:team_pk>/<str:token>/materials/<int:item>/upload-image/",
        documents.RescueDocumentAnswerImageUploadView.as_view(),
        name="team_material_upload_image",
    ),
]
