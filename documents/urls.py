"""Tournament-scoped Documents, Cabinet and team portal URLs.

Mounted under ``/t/<slug:slug>/``: one set of pages for every sport, in three namespaces. The site
template library sits beside them, without a tournament.
"""

from django.urls import include, path

from core.web.routes import route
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

_ITEM = "leagues/<str:abbrev>/documents/<int:pk>/"
_REVIEW = _ITEM + "review/<int:team_pk>/"

# A league's documents are addressed by pk under the league (``leagues/<abbrev>/documents/<pk>/``).
documents_urls = [
    route("documents/", hub.DocumentsHubView, "hub"),
    route("documents/status/", submissions.SubmissionsView, "submissions"),
    route("documents/reviewers/", reviewers.ReviewersView, "reviewers"),
    route("documents/answers/", answers_view.AnswersView, "answers"),
    route("documents/my-reviews/", review.MyReviewsView, "my_reviews"),
    route("documents/import-teams/", items.ImportTeamsView, "import_teams"),
    route("documents/types/", type_views.TournamentTypesView, "tournament_types"),
    route("documents/types/<int:pk>/", type_views.TournamentTypeEditView, "tournament_type_edit"),
    route(
        "documents/types/<int:pk>/update/",
        type_views.TournamentTypeUpdateView,
        "tournament_type_update",
    ),
    route("documents/images/<str:key>/", file_serving.AnswerImageView, "answer_image"),
    route("leagues/<str:abbrev>/documents/add/", items.DocumentAddView, "add"),
    route("leagues/<str:abbrev>/documents/add/files/", items.DocumentAddFilesView, "add_files"),
    route(_ITEM, items.ItemSettingsView, "settings"),
    route(_ITEM + "files/", items.ItemFilesView, "files"),
    route(_ITEM + "delete/", items.ItemDeleteView, "delete"),
    route(_ITEM + "reset/", items.ItemResetView, "reset"),
    route(_ITEM + "teams/", items.DocumentTeamsView, "teams"),
    route(_REVIEW, review.ReviewFormView, "review_team"),
    route(_ITEM + "team/<int:team_pk>/", review_overview.ReviewOverviewView, "review_overview"),
    route(_REVIEW + "save/", review.ReviewSaveView, "review_save"),
    route(_REVIEW + "submit/", review.ReviewSubmitView, "review_submit"),
    route(_REVIEW + "reopen/", review_overview.ReviewReopenView, "review_reopen"),
    route(_REVIEW + "ask-reopen/", review.ReviewAskReopenView, "review_ask_reopen"),
    route(_REVIEW + "conflict/", review.ReviewConflictView, "review_conflict"),
    route(
        _REVIEW + "clear-conflict/",
        review_overview.ReviewClearConflictView,
        "review_clear_conflict",
    ),
    route(_REVIEW + "files/<str:question_id>/", review.ReviewFileServeView, "review_file"),
]

cabinet_urls = [
    route("cabinet/", cabinet.CabinetBrowseView, "browse"),
    route("cabinet/everyone/", cabinet.CabinetFolderView, "everyone"),
    route("cabinet/sport/<str:sport>/", cabinet.CabinetFolderView, "sport"),
    route("cabinet/league/<str:abbrev>/", cabinet.CabinetFolderView, "league"),
    route("cabinet/team/<int:team_pk>/", cabinet.CabinetFolderView, "team"),
    route("cabinet/files/<int:file_pk>/", cabinet.CabinetServeView, "file"),
]

_TEAM = "team/<int:team_pk>/"

#: The team's own pages: a signed-in contact of the team, or staff via View as team. No token.
portal_urls = [
    route(_TEAM, portal.TeamPortalHomeView, "home"),
    route(_TEAM + "calendar/", portal.TeamPortalCalendarView, "calendar"),
    route(_TEAM + "documents/", portal.TeamPortalDocumentsView, "documents"),
    route(_TEAM + "files/", cabinet.TeamFilesView, "files"),
    route(_TEAM + "calendar/data/", portal.TeamPortalCalendarDataView, "calendar_data"),
    route(_TEAM + "cabinet/files/<int:file_pk>/", cabinet.TeamCabinetDownloadView, "cabinet_file"),
    route(_TEAM + "autosave-setting/", portal.AutosaveSettingView, "autosave_setting"),
    route(_TEAM + "documents/<int:pk>/", portal_views.DocumentFormView, "document"),
    route(
        _TEAM + "documents/<int:pk>/upload-image/",
        portal_api.AnswerImageUploadView,
        "document_upload_image",
    ),
    route(_TEAM + "documents/<int:pk>/answer/", portal_api.AnswerView, "answer"),
    route(_TEAM + "documents/<int:pk>/answer-file/", portal_api.AnswerFileView, "answer_file"),
    route(
        _TEAM + "documents/<int:pk>/answer-file/remove/",
        portal_api.AnswerFileRemoveView,
        "answer_file_remove",
    ),
    route(_TEAM + "documents/<int:pk>/submit/", portal_api.SubmitView, "submit"),
    route(_TEAM + "documents/<int:pk>/share/", portal_api.ShareView, "share"),
]

#: The site libraries of templates and scoring graphs: no tournament in the URL, site admins only.
site_urls = [
    route("document-types/", type_views.SiteTypesView, "types"),
    route("document-types/export/", type_views.SiteTypesExportView, "types_export"),
    route("document-types/<int:pk>/", type_views.SiteTypeEditView, "type_edit"),
    route("document-types/<int:pk>/copy/", type_views.SiteTypeCopyView, "type_copy"),
    route("scoring-graphs/", graph_views.SiteGraphsView, "scoring_library"),
    route("scoring-graphs/<int:pk>/", graph_views.ScoringLibraryEditView, "scoring_library_edit"),
    route(
        "scoring-graphs/<int:pk>/copy/", graph_views.LibraryCopyGraphView, "scoring_library_copy"
    ),
]

#: Namespace -> patterns, mounted at the site root (``rcj_scoreboard.urls``): the tournament
#: pages under ``/t/<slug>/``, the site library beside them.
NAMESPACES = {
    "documents": [path("t/<slug:slug>/", include(documents_urls)), *site_urls],
    "cabinet": [path("t/<slug:slug>/", include(cabinet_urls))],
    "portal": [path("t/<slug:slug>/", include(portal_urls))],
}
