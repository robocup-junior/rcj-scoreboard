"""Interview URLs. Namespace -> patterns, mounted at the site root (``rcj_scoreboard.urls``)."""

from django.urls import include, path

from interviews import (
    assignment_views,
    editor_views,
    hub,
    schedule_views,
    score_views,
    site_views,
    team_views,
)

_SCORE = "interviews/<int:pk>/teams/<int:team_pk>/score/"

#: Under ``/t/<slug:slug>/``, for every sport (``?sport=``).
tournament_urls = [
    # The organizer pages (``Cap.INTERVIEWS_CONFIGURE``).
    path("interviews/", hub.HubView.as_view(), name="hub"),
    path(
        "interviews/interviewers/", assignment_views.AssignmentsView.as_view(), name="assignments"
    ),
    path("interviews/status/", hub.StatusView.as_view(), name="status"),
    path("interviews/schedule/", schedule_views.ScheduleView.as_view(), name="schedule"),
    path("interviews/templates/", editor_views.TemplatesView.as_view(), name="templates"),
    path("interviews/templates/new/", editor_views.TemplateNewView.as_view(), name="template_new"),
    path(
        "interviews/templates/<int:pk>/",
        editor_views.TemplateEditView.as_view(),
        name="template_edit",
    ),
    path(
        "interviews/templates/<int:pk>/delete/",
        editor_views.TemplateDeleteView.as_view(),
        name="template_delete",
    ),
    path("interviews/add/", editor_views.InterviewAddView.as_view(), name="interview_add"),
    path("interviews/<int:pk>/", editor_views.InterviewEditView.as_view(), name="interview_edit"),
    path("interviews/<int:pk>/delete/", hub.InterviewDeleteView.as_view(), name="interview_delete"),
    path("interviews/<int:pk>/teams/<int:team_pk>/", team_views.TeamView.as_view(), name="team"),
    path(
        "interviews/<int:pk>/teams/<int:team_pk>/reopen/",
        team_views.ScoreReopenView.as_view(),
        name="score_reopen",
    ),
    path(
        "interviews/<int:pk>/teams/<int:team_pk>/clear-conflict/",
        team_views.ConflictClearView.as_view(),
        name="conflict_clear",
    ),
    # The interviewer pages (``Cap.INTERVIEW_SCORE``).
    path("interviews/my/", score_views.MyInterviewsView.as_view(), name="my_interviews"),
    path(_SCORE, score_views.ScoreFormView.as_view(), name="score"),
    path(_SCORE + "save/", score_views.ScoreSaveView.as_view(), name="score_save"),
    path(_SCORE + "submit/", score_views.ScoreSubmitView.as_view(), name="score_submit"),
    path(_SCORE + "conflict/", score_views.ScoreConflictView.as_view(), name="score_conflict"),
    path(
        _SCORE + "ask-reopen/",
        score_views.ScoreAskReopenView.as_view(),
        name="score_ask_reopen",
    ),
]

#: The site template library: no tournament in the URL, site admins only.
site_urls = [
    path("interview-templates/", site_views.LibraryView.as_view(), name="library"),
    path("interview-templates/new/", site_views.LibraryNewView.as_view(), name="library_new"),
    path(
        "interview-templates/<int:pk>/", site_views.LibraryEditView.as_view(), name="library_edit"
    ),
    path(
        "interview-templates/<int:pk>/copy/",
        site_views.LibraryCopyRowView.as_view(),
        name="library_copy",
    ),
    path(
        "interview-templates/<int:pk>/delete/",
        site_views.LibraryDeleteView.as_view(),
        name="library_delete",
    ),
]

NAMESPACES = {"interviews": [path("t/<slug:slug>/", include(tournament_urls)), *site_urls]}
