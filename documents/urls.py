"""Tournament-scoped Documents, Cabinet, team portal and Surveys URLs.

Mounted under ``/t/<slug:slug>/``: one set of pages for every sport, in four namespaces, plus
the 308 redirects (in ``documents``) that keep every old team-facing link and the staff pages
that were on ``main`` working.
"""

from django.http import HttpResponsePermanentRedirect
from django.urls import path
from django.views.generic import RedirectView

from documents import cabinet, hub, portal, review, submissions, submit, surveys

# A path ending in ``/<int:item>/`` is the document with that pk; the same name without it is
# Rescue's one ``document`` per league (until Rescue documents are ordinary ones).
documents_urls = [
    path("documents/", hub.DocumentsHubView.as_view(), name="hub"),
    path("documents/rescue/", hub.RescueDocumentAdminHubView.as_view(), name="rescue_hub"),
    path("documents/submissions/", submissions.SubmissionsView.as_view(), name="submissions"),
    path("documents/teams/", hub.RescueTeamDocumentListView.as_view(), name="teams"),
    path("documents/my-reviews/", review.MyReviewsView.as_view(), name="my_reviews"),
    path("documents/import-teams/", hub.ImportTeamsView.as_view(), name="import_teams"),
    path("documents/mail-texts/", hub.MailTextsView.as_view(), name="mail_texts"),
    path("documents/reviewers/", hub.ReviewersView.as_view(), name="reviewers"),
    path("documents/use-standard/", hub.UseStandardItemsView.as_view(), name="use_standard"),
    path(
        "documents/images/<str:key>/",
        submit.AnswerImageView.as_view(),
        name="answer_image",
    ),
    # An item for everyone or for all soccer teams has no league in its URL (P-M3).
    path("documents/<int:pk>/", hub.ItemSettingsView.as_view(), name="settings_wide"),
    path("documents/<int:pk>/files/", hub.ItemFilesView.as_view(), name="files_wide"),
    path("documents/<int:pk>/delete/", hub.ItemDeleteView.as_view(), name="delete_wide"),
    path("documents/<int:pk>/results/", hub.ItemResultsView.as_view(), name="results"),
    path(
        "leagues/<str:abbrev>/documents/settings/",
        hub.DocumentSettingsView.as_view(),
        name="settings",
    ),
    path(
        "leagues/<str:abbrev>/documents/<int:pk>/", hub.ItemSettingsView.as_view(), name="settings"
    ),
    path(
        "leagues/<str:abbrev>/documents/<int:pk>/files/", hub.ItemFilesView.as_view(), name="files"
    ),
    path(
        "leagues/<str:abbrev>/documents/<int:pk>/delete/",
        hub.ItemDeleteView.as_view(),
        name="delete",
    ),
    path(
        "leagues/<str:abbrev>/documents/<int:pk>/reset/",
        hub.ItemResetView.as_view(),
        name="reset",
    ),
    path(
        "leagues/<str:abbrev>/documents/review-config/",
        review.ReviewConfigView.as_view(),
        name="review_config",
    ),
    path(
        "leagues/<str:abbrev>/documents/review-assignments/",
        review.ReviewAssignmentView.as_view(),
        name="review_assignments",
    ),
    path(
        "leagues/<str:abbrev>/documents/review-status/",
        review.ReviewStatusView.as_view(),
        name="review_status",
    ),
    path(
        "leagues/<str:abbrev>/documents/review/",
        review.ReviewQueueView.as_view(),
        name="review_queue",
    ),
    path(
        "leagues/<str:abbrev>/documents/review/<int:team_pk>/",
        review.ReviewFormView.as_view(),
        name="review_team",
    ),
    path(
        "leagues/<str:abbrev>/documents/review/<int:team_pk>/files/<int:file_pk>/",
        review.ReviewFileServeView.as_view(),
        name="review_file",
    ),
    path(
        "leagues/<str:abbrev>/documents/<int:item>/review-config/",
        review.ReviewConfigView.as_view(),
        name="review_config",
    ),
    path(
        "leagues/<str:abbrev>/documents/<int:item>/review-assignments/",
        review.ReviewAssignmentView.as_view(),
        name="review_assignments",
    ),
    path(
        "leagues/<str:abbrev>/documents/<int:item>/review-status/",
        review.ReviewStatusView.as_view(),
        name="review_status",
    ),
    path(
        "leagues/<str:abbrev>/documents/<int:item>/review/",
        review.ReviewQueueView.as_view(),
        name="review_queue",
    ),
    path(
        "leagues/<str:abbrev>/documents/<int:item>/review/<int:team_pk>/",
        review.ReviewFormView.as_view(),
        name="review_team",
    ),
    path(
        "leagues/<str:abbrev>/documents/<int:item>/review/<int:team_pk>/files/<int:file_pk>/",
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

_TEAM = "team/<int:team_pk>/<str:token>/"

portal_urls = [
    path(
        "portal-access/<int:team_pk>/create/", portal.TeamPortalCreateView.as_view(), name="create"
    ),
    path(
        "portal-access/<int:team_pk>/regenerate/",
        portal.TeamPortalRegenerateView.as_view(),
        name="regenerate",
    ),
    path(_TEAM, portal.TeamPortalHomeView.as_view(), name="home"),
    path(_TEAM + "calendar/", portal.TeamPortalCalendarView.as_view(), name="calendar"),
    path(_TEAM + "cabinet/", cabinet.TeamCabinetView.as_view(), name="cabinet"),
    path(
        _TEAM + "cabinet/files/<int:file_pk>/",
        cabinet.TeamCabinetDownloadView.as_view(),
        name="cabinet_file",
    ),
    path(_TEAM + "document/", submit.DocumentFormView.as_view(), name="document"),
    path(
        _TEAM + "document/upload-image/",
        submit.AnswerImageUploadView.as_view(),
        name="document_upload_image",
    ),
    path(_TEAM + "documents/<int:item>/", submit.DocumentFormView.as_view(), name="document"),
    path(
        _TEAM + "documents/<int:item>/upload-image/",
        submit.AnswerImageUploadView.as_view(),
        name="document_upload_image",
    ),
    path(_TEAM + "survey/<int:survey_pk>/", surveys.SurveyFormView.as_view(), name="survey"),
]

surveys_urls = [
    path("surveys/", surveys.SurveyListView.as_view(), name="list"),
    path("surveys/<int:pk>/edit/", surveys.SurveyBuilderView.as_view(), name="edit"),
    path("surveys/<int:pk>/answers/", surveys.SurveyAnswersView.as_view(), name="answers"),
    path(
        "surveys/<int:pk>/answers/files/<int:file_pk>/",
        surveys.SurveyFileServeView.as_view(),
        name="answer_file",
    ),
]


class PermanentRedirect308(HttpResponsePermanentRedirect):
    """Like a 301, but the browser repeats the request with its method and body."""

    status_code = 308


class LegacyRedirect(RedirectView):
    """An old path to its new one, with the URL kwargs (token included) and the query string."""

    permanent = True
    query_string = True

    def dispatch(self, request, *args, **kwargs):
        return PermanentRedirect308(self.get_redirect_url(*args, **kwargs))


_OLD_DOCS = "leagues/<str:abbrev>/rescue/document-config/"

#: Old path (under ``/t/<slug>/``) -> new URL name. The team-facing ones were emailed or are stored
#: in rich-text answers; the rest were already on ``main``.
LEGACY = (
    ("rescue/team/<int:team_pk>/<str:token>/", "portal:home"),
    ("rescue/team/<int:team_pk>/<str:token>/cabinet/", "portal:cabinet"),
    ("rescue/team/<int:team_pk>/<str:token>/cabinet/files/<int:file_pk>/", "portal:cabinet_file"),
    ("rescue/team/<int:team_pk>/<str:token>/document/", "portal:document"),
    (
        "rescue/team/<int:team_pk>/<str:token>/document/upload-image/",
        "portal:document_upload_image",
    ),
    ("rescue/team/<int:team_pk>/<str:token>/survey/<int:survey_pk>/", "portal:survey"),
    ("team/<int:team_pk>/<str:token>/materials/<int:item>/", "portal:document"),
    (
        "team/<int:team_pk>/<str:token>/materials/<int:item>/upload-image/",
        "portal:document_upload_image",
    ),
    ("rescue/document-images/<str:key>/", "documents:answer_image"),
    ("rescue/my-reviews/", "documents:my_reviews"),
    ("rescue/document-admin/", "documents:rescue_hub"),
    ("rescue/document-config/teams/", "documents:teams"),
    (_OLD_DOCS, "documents:settings"),
    (_OLD_DOCS + "review-config/", "documents:review_config"),
    (_OLD_DOCS + "review-assignments/", "documents:review_assignments"),
    (_OLD_DOCS + "review-status/", "documents:review_status"),
    (_OLD_DOCS + "review/", "documents:review_queue"),
    (_OLD_DOCS + "review/<int:team_pk>/", "documents:review_team"),
    (_OLD_DOCS + "review/<int:team_pk>/files/<int:file_pk>/", "documents:review_file"),
    ("rescue/cabinet/", "cabinet:browse"),
    ("rescue/cabinet/league/<str:abbrev>/", "cabinet:league"),
    ("rescue/cabinet/team/<int:team_pk>/", "cabinet:team"),
    ("rescue/cabinet/files/<int:file_pk>/", "cabinet:file"),
    ("rescue/surveys/", "surveys:list"),
    ("rescue/surveys/<int:pk>/edit/", "surveys:edit"),
    ("rescue/surveys/<int:pk>/answers/", "surveys:answers"),
    ("rescue/surveys/<int:pk>/answers/files/<int:file_pk>/", "surveys:answer_file"),
)

documents_urls += [
    path(
        old,
        LegacyRedirect.as_view(pattern_name=name),
        # Rich-text answers keep the old image URL, so the sanitizer must still know it.
        name="legacy_answer_image" if name == "documents:answer_image" else None,
    )
    for old, name in LEGACY
]

#: Namespace -> patterns, each mounted under ``/t/<slug>/`` (``rcj_scoreboard.urls``).
NAMESPACES = {
    "documents": documents_urls,
    "cabinet": cabinet_urls,
    "portal": portal_urls,
    "surveys": surveys_urls,
}
