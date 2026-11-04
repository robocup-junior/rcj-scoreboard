"""Tournament-scoped team materials URLs (#402), mounted under ``/t/<slug:slug>/``.

The soccer side of the document system (``rescue.documents``): TDP, poster, video and
engineering journal per league. Rescue keeps its own ``rescue:`` names."""

from django.urls import path

from rescue import documents, materials, portal, review

app_name = "materials"

urlpatterns = [
    path("materials/", materials.MaterialsHubView.as_view(), name="hub"),
    path(
        "leagues/<str:abbrev>/materials/setup/",
        materials.LeagueMaterialsSetupView.as_view(),
        name="league_setup",
    ),
    path(
        "leagues/<str:abbrev>/materials/<slug:kind>/",
        materials.MaterialConfigView.as_view(),
        name="config",
    ),
    path(
        "materials/my-reviews/",
        materials.MaterialsMyReviewsView.as_view(),
        name="my_reviews",
    ),
    path(
        "leagues/<str:abbrev>/materials/<slug:kind>/review-config/",
        review.RescueReviewConfigView.as_view(),
        name="review_config",
    ),
    path(
        "leagues/<str:abbrev>/materials/<slug:kind>/review-assignments/",
        review.RescueReviewAssignmentView.as_view(),
        name="review_assignments",
    ),
    path(
        "leagues/<str:abbrev>/materials/<slug:kind>/review-status/",
        review.RescueReviewStatusView.as_view(),
        name="review_status",
    ),
    path(
        "leagues/<str:abbrev>/materials/<slug:kind>/review/",
        review.RescueDocumentReviewQueueView.as_view(),
        name="review_queue",
    ),
    path(
        "leagues/<str:abbrev>/materials/<slug:kind>/review/<int:team_pk>/",
        review.RescueDocumentReviewFormView.as_view(),
        name="review_team",
    ),
    path(
        "leagues/<str:abbrev>/materials/<slug:kind>/review/<int:team_pk>/files/<int:file_pk>/",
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
        "team/<int:team_pk>/<str:token>/materials/<slug:kind>/",
        documents.RescueDocumentFormView.as_view(),
        name="team_material",
    ),
    path(
        "team/<int:team_pk>/<str:token>/materials/<slug:kind>/upload-image/",
        documents.RescueDocumentAnswerImageUploadView.as_view(),
        name="team_material_upload_image",
    ),
]
