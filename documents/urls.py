"""Tournament-scoped Documents, Cabinet and team portal URLs.

Mounted under ``/t/<slug:slug>/``: one set of pages for every sport, in three namespaces. The site
template library sits beside them, without a tournament.
"""

from django.urls import include, path

from documents import (
    answers_view,
    cabinet,
    file_serving,
    hub,
    items,
    portal,
    portal_api,
    portal_views,
    review,
    review_overview,
    reviewers,
    submissions,
    type_views,
)
from documents.graphs import views as graph_views

# A league's documents are addressed by pk under the league (``leagues/<abbrev>/documents/<pk>/``).
documents_urls = [
    path("documents/", hub.DocumentsHubView.as_view(), name="hub"),
    path("documents/status/", submissions.SubmissionsView.as_view(), name="submissions"),
    path("documents/reviewers/", reviewers.ReviewersView.as_view(), name="reviewers"),
    path("documents/answers/", answers_view.AnswersView.as_view(), name="answers"),
    path("documents/my-reviews/", review.MyReviewsView.as_view(), name="my_reviews"),
    path("documents/import-teams/", items.ImportTeamsView.as_view(), name="import_teams"),
    path(
        "documents/types/",
        type_views.TournamentTypesView.as_view(),
        name="tournament_types",
    ),
    path(
        "documents/types/<int:pk>/",
        type_views.TournamentTypeEditView.as_view(),
        name="tournament_type_edit",
    ),
    path(
        "documents/types/<int:pk>/update/",
        type_views.TournamentTypeUpdateView.as_view(),
        name="tournament_type_update",
    ),
    path(
        "documents/images/<str:key>/",
        file_serving.AnswerImageView.as_view(),
        name="answer_image",
    ),
    path(
        "leagues/<str:abbrev>/documents/add/",
        items.DocumentAddView.as_view(),
        name="add",
    ),
    path(
        "leagues/<str:abbrev>/documents/add/files/",
        items.DocumentAddFilesView.as_view(),
        name="add_files",
    ),
    path(
        "leagues/<str:abbrev>/documents/<int:pk>/",
        items.ItemSettingsView.as_view(),
        name="settings",
    ),
    path(
        "leagues/<str:abbrev>/documents/<int:pk>/files/",
        items.ItemFilesView.as_view(),
        name="files",
    ),
    path(
        "leagues/<str:abbrev>/documents/<int:pk>/delete/",
        items.ItemDeleteView.as_view(),
        name="delete",
    ),
    path(
        "leagues/<str:abbrev>/documents/<int:pk>/reset/",
        items.ItemResetView.as_view(),
        name="reset",
    ),
    path(
        "leagues/<str:abbrev>/documents/<int:pk>/teams/",
        items.DocumentTeamsView.as_view(),
        name="teams",
    ),
    path(
        "leagues/<str:abbrev>/documents/<int:pk>/review/<int:team_pk>/",
        review.ReviewFormView.as_view(),
        name="review_team",
    ),
    path(
        "leagues/<str:abbrev>/documents/<int:pk>/team/<int:team_pk>/",
        review_overview.ReviewOverviewView.as_view(),
        name="review_overview",
    ),
    path(
        "leagues/<str:abbrev>/documents/<int:pk>/review/<int:team_pk>/save/",
        review.ReviewSaveView.as_view(),
        name="review_save",
    ),
    path(
        "leagues/<str:abbrev>/documents/<int:pk>/review/<int:team_pk>/submit/",
        review.ReviewSubmitView.as_view(),
        name="review_submit",
    ),
    path(
        "leagues/<str:abbrev>/documents/<int:pk>/review/<int:team_pk>/reopen/",
        review_overview.ReviewReopenView.as_view(),
        name="review_reopen",
    ),
    path(
        "leagues/<str:abbrev>/documents/<int:pk>/review/<int:team_pk>/ask-reopen/",
        review.ReviewAskReopenView.as_view(),
        name="review_ask_reopen",
    ),
    path(
        "leagues/<str:abbrev>/documents/<int:pk>/review/<int:team_pk>/conflict/",
        review.ReviewConflictView.as_view(),
        name="review_conflict",
    ),
    path(
        "leagues/<str:abbrev>/documents/<int:pk>/review/<int:team_pk>/clear-conflict/",
        review_overview.ReviewClearConflictView.as_view(),
        name="review_clear_conflict",
    ),
    path(
        "leagues/<str:abbrev>/documents/<int:pk>/review/<int:team_pk>/files/<str:question_id>/",
        review.ReviewFileServeView.as_view(),
        name="review_file",
    ),
]

cabinet_urls = [
    path("cabinet/", cabinet.CabinetBrowseView.as_view(), name="browse"),
    path("cabinet/everyone/", cabinet.CabinetFolderView.as_view(), name="everyone"),
    path("cabinet/sport/<str:sport>/", cabinet.CabinetFolderView.as_view(), name="sport"),
    path("cabinet/league/<str:abbrev>/", cabinet.CabinetFolderView.as_view(), name="league"),
    path("cabinet/team/<int:team_pk>/", cabinet.CabinetFolderView.as_view(), name="team"),
    path("cabinet/files/<int:file_pk>/", cabinet.CabinetServeView.as_view(), name="file"),
]

_TEAM = "team/<int:team_pk>/"

#: The team's own pages: a signed-in contact of the team, or staff via View as team. No token.
portal_urls = [
    path(_TEAM, portal.TeamPortalHomeView.as_view(), name="home"),
    path(_TEAM + "calendar/", portal.TeamPortalCalendarView.as_view(), name="calendar"),
    path(_TEAM + "documents/", portal.TeamPortalDocumentsView.as_view(), name="documents"),
    path(_TEAM + "files/", cabinet.TeamFilesView.as_view(), name="files"),
    path(
        _TEAM + "calendar/data/", portal.TeamPortalCalendarDataView.as_view(), name="calendar_data"
    ),
    path(
        _TEAM + "cabinet/files/<int:file_pk>/",
        cabinet.TeamCabinetDownloadView.as_view(),
        name="cabinet_file",
    ),
    path(
        _TEAM + "autosave-setting/",
        portal.AutosaveSettingView.as_view(),
        name="autosave_setting",
    ),
    path(_TEAM + "documents/<int:pk>/", portal_views.DocumentFormView.as_view(), name="document"),
    path(
        _TEAM + "documents/<int:pk>/upload-image/",
        portal_api.AnswerImageUploadView.as_view(),
        name="document_upload_image",
    ),
    path(_TEAM + "documents/<int:pk>/answer/", portal_api.AnswerView.as_view(), name="answer"),
    path(
        _TEAM + "documents/<int:pk>/answer-file/",
        portal_api.AnswerFileView.as_view(),
        name="answer_file",
    ),
    path(
        _TEAM + "documents/<int:pk>/answer-file/remove/",
        portal_api.AnswerFileRemoveView.as_view(),
        name="answer_file_remove",
    ),
    path(_TEAM + "documents/<int:pk>/submit/", portal_api.SubmitView.as_view(), name="submit"),
    path(_TEAM + "documents/<int:pk>/share/", portal_api.ShareView.as_view(), name="share"),
]

#: The site libraries of templates and scoring graphs: no tournament in the URL, site admins only.
site_urls = [
    path("document-types/", type_views.SiteTypesView.as_view(), name="types"),
    path("document-types/export/", type_views.SiteTypesExportView.as_view(), name="types_export"),
    path("document-types/<int:pk>/", type_views.SiteTypeEditView.as_view(), name="type_edit"),
    path("document-types/<int:pk>/copy/", type_views.SiteTypeCopyView.as_view(), name="type_copy"),
    path("scoring-graphs/", graph_views.SiteGraphsView.as_view(), name="scoring_library"),
    path(
        "scoring-graphs/<int:pk>/",
        graph_views.ScoringLibraryEditView.as_view(),
        name="scoring_library_edit",
    ),
    path(
        "scoring-graphs/<int:pk>/copy/",
        graph_views.LibraryCopyGraphView.as_view(),
        name="scoring_library_copy",
    ),
]

#: Namespace -> patterns, mounted at the site root (``rcj_scoreboard.urls``): the tournament
#: pages under ``/t/<slug>/``, the site library beside them.
NAMESPACES = {
    "documents": [path("t/<slug:slug>/", include(documents_urls)), *site_urls],
    "cabinet": [path("t/<slug:slug>/", include(cabinet_urls))],
    "portal": [path("t/<slug:slug>/", include(portal_urls))],
}
