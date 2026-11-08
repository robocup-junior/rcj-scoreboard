"""Tournament-scoped Documents, Cabinet, team portal and Surveys URLs.

Mounted under ``/t/<slug:slug>/``: one set of pages for every sport, in four namespaces, plus
the 308 redirects (in ``documents``) that keep every old team-facing link and the staff pages
that were on ``main`` working.
"""

from urllib.parse import parse_qs, urlencode

from django.http import Http404, HttpResponsePermanentRedirect
from django.urls import include, path
from django.views.generic import RedirectView

from core.models import League
from documents import cabinet, hub, items, portal, review, submissions, submit, surveys, type_views
from documents.models import Document

# A league's documents are addressed by pk (``<int:pk>`` on the settings pages, ``<int:item>`` on
# the review and portal ones).
documents_urls = [
    path("documents/", hub.DocumentsHubView.as_view(), name="hub"),
    path("documents/submissions/", submissions.SubmissionsView.as_view(), name="submissions"),
    path("documents/my-reviews/", review.MyReviewsView.as_view(), name="my_reviews"),
    path("documents/import-teams/", items.ImportTeamsView.as_view(), name="import_teams"),
    path("documents/reviewers/", hub.ReviewersView.as_view(), name="reviewers"),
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
        "documents/types/<int:pk>/rubric/",
        type_views.TournamentTypeRubricView.as_view(),
        name="tournament_type_rubric",
    ),
    path(
        "documents/images/<str:key>/",
        submit.AnswerImageView.as_view(),
        name="answer_image",
    ),
    # An item for everyone or for all soccer teams has no league in its URL (P-M3).
    path("documents/<int:pk>/", items.ItemSettingsView.as_view(), name="settings_wide"),
    path("documents/<int:pk>/files/", items.ItemFilesView.as_view(), name="files_wide"),
    path("documents/<int:pk>/delete/", items.ItemDeleteView.as_view(), name="delete_wide"),
    path("documents/<int:pk>/results/", items.ItemResultsView.as_view(), name="results"),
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
        hub.DocumentTeamsView.as_view(),
        name="teams",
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


class LegacyDocumentRedirect(LegacyRedirect):
    """An old path that meant "the league's one document" (Rescue had exactly one): it goes to
    the same page of the league's first document. The league is the URL's ``abbrev``, or the
    team's (``team_pk``)."""

    #: The URL kwarg that names the document in the new path (``pk`` or ``item``).
    kwarg = "item"

    def get_redirect_url(self, *args, **kwargs):
        leagues = League.objects.filter(tournament__slug=kwargs["slug"])
        if "team_pk" in kwargs:
            leagues = leagues.filter(teams__pk=kwargs["team_pk"])
        else:
            leagues = leagues.filter(abbrev=kwargs["abbrev"].upper())
        document = Document.objects.filter(league__in=leagues).order_by("order", "id").first()
        if document is None:
            raise Http404("This league has no document.")
        return super().get_redirect_url(*args, **{**kwargs, self.kwarg: document.pk})


class LegacyRescueHubRedirect(LegacyRedirect):
    """The old Rescue document admin pages: the one hub, on Rescue."""

    def get_redirect_url(self, *args, **kwargs):
        url, _, query = super().get_redirect_url(*args, **kwargs).partition("?")
        params = parse_qs(query)
        params["sport"] = [League.Type.RESCUE]
        return f"{url}?{urlencode(params, doseq=True)}"


_OLD_DOCS = "leagues/<str:abbrev>/rescue/document-config/"
_OLD_TEAM = "rescue/team/<int:team_pk>/<str:token>/"

#: Old path (under ``/t/<slug>/``) -> new URL name. The team-facing ones were emailed or are stored
#: in rich-text answers; the rest were already on ``main``.
LEGACY = (
    (_OLD_TEAM, "portal:home"),
    (_OLD_TEAM + "cabinet/", "portal:cabinet"),
    (_OLD_TEAM + "cabinet/files/<int:file_pk>/", "portal:cabinet_file"),
    (_OLD_TEAM + "survey/<int:survey_pk>/", "portal:survey"),
    ("team/<int:team_pk>/<str:token>/materials/<int:item>/", "portal:document"),
    (
        "team/<int:team_pk>/<str:token>/materials/<int:item>/upload-image/",
        "portal:document_upload_image",
    ),
    ("rescue/document-images/<str:key>/", "documents:answer_image"),
    ("rescue/my-reviews/", "documents:my_reviews"),
    ("rescue/cabinet/", "cabinet:browse"),
    ("rescue/cabinet/league/<str:abbrev>/", "cabinet:league"),
    ("rescue/cabinet/team/<int:team_pk>/", "cabinet:team"),
    ("rescue/cabinet/files/<int:file_pk>/", "cabinet:file"),
    ("rescue/surveys/", "surveys:list"),
    ("rescue/surveys/<int:pk>/edit/", "surveys:edit"),
    ("rescue/surveys/<int:pk>/answers/", "surveys:answers"),
    ("rescue/surveys/<int:pk>/answers/files/<int:file_pk>/", "surveys:answer_file"),
)

#: Old paths of Rescue's one document per league -> the page of the league's first document.
LEGACY_DOCUMENT = (
    (_OLD_TEAM + "document/", "portal:document", "item"),
    (_OLD_TEAM + "document/upload-image/", "portal:document_upload_image", "item"),
    (_OLD_DOCS, "documents:settings", "pk"),
    (_OLD_DOCS + "review-config/", "documents:review_config", "item"),
    (_OLD_DOCS + "review-assignments/", "documents:review_assignments", "item"),
    (_OLD_DOCS + "review-status/", "documents:review_status", "item"),
    (_OLD_DOCS + "review/", "documents:review_queue", "item"),
    (_OLD_DOCS + "review/<int:team_pk>/", "documents:review_team", "item"),
    (_OLD_DOCS + "review/<int:team_pk>/files/<int:file_pk>/", "documents:review_file", "item"),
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
documents_urls += [
    path(old, LegacyDocumentRedirect.as_view(pattern_name=name, kwarg=kwarg))
    for old, name, kwarg in LEGACY_DOCUMENT
]
documents_urls += [
    path(old, LegacyRescueHubRedirect.as_view(pattern_name="documents:hub"))
    for old in ("rescue/document-admin/", "rescue/document-config/teams/")
]

#: The site type library: no tournament in the URL, superusers only.
site_urls = [
    path("document-types/", type_views.SiteTypesView.as_view(), name="types"),
    path("document-types/export/", type_views.SiteTypesExportView.as_view(), name="types_export"),
    path("document-types/<int:pk>/", type_views.SiteTypeEditView.as_view(), name="type_edit"),
    path(
        "document-types/<int:pk>/rubric/",
        type_views.SiteTypeRubricView.as_view(),
        name="type_rubric",
    ),
]

#: Namespace -> patterns, mounted at the site root (``rcj_scoreboard.urls``): the tournament
#: pages under ``/t/<slug>/``, the site library beside them.
NAMESPACES = {
    "documents": [path("t/<slug:slug>/", include(documents_urls)), *site_urls],
    "cabinet": [path("t/<slug:slug>/", include(cabinet_urls))],
    "portal": [path("t/<slug:slug>/", include(portal_urls))],
    "surveys": [path("t/<slug:slug>/", include(surveys_urls))],
}
