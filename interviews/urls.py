"""Interview URLs. Namespace -> patterns, mounted at the site root (``rcj_scoreboard.urls``)."""

from django.urls import include, path

from core.web.routes import route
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
    route("interviews/", hub.HubView, "hub"),
    route("interviews/interviewers/", assignment_views.AssignmentsView, "assignments"),
    route("interviews/status/", hub.StatusView, "status"),
    route("interviews/schedule/", schedule_views.ScheduleView, "schedule"),
    route("interviews/templates/", editor_views.TemplatesView, "templates"),
    route("interviews/templates/new/", editor_views.TemplateNewView, "template_new"),
    route("interviews/templates/<int:pk>/", editor_views.TemplateEditView, "template_edit"),
    route(
        "interviews/templates/<int:pk>/delete/", editor_views.TemplateDeleteView, "template_delete"
    ),
    route("interviews/add/", editor_views.InterviewAddView, "interview_add"),
    route("interviews/<int:pk>/", editor_views.InterviewEditView, "interview_edit"),
    route("interviews/<int:pk>/delete/", hub.InterviewDeleteView, "interview_delete"),
    route("interviews/<int:pk>/teams/<int:team_pk>/", team_views.TeamView, "team"),
    route(
        "interviews/<int:pk>/teams/<int:team_pk>/reopen/",
        team_views.ScoreReopenView,
        "score_reopen",
    ),
    route(
        "interviews/<int:pk>/teams/<int:team_pk>/clear-conflict/",
        team_views.ConflictClearView,
        "conflict_clear",
    ),
    # The interviewer pages (``Cap.INTERVIEW_SCORE``).
    route("interviews/my/", score_views.MyInterviewsView, "my_interviews"),
    route(_SCORE, score_views.ScoreFormView, "score"),
    route(_SCORE + "save/", score_views.ScoreSaveView, "score_save"),
    route(_SCORE + "submit/", score_views.ScoreSubmitView, "score_submit"),
    route(_SCORE + "conflict/", score_views.ScoreConflictView, "score_conflict"),
    route(_SCORE + "ask-reopen/", score_views.ScoreAskReopenView, "score_ask_reopen"),
]

#: The site template library: no tournament in the URL, site admins only.
site_urls = [
    route("interview-templates/", site_views.LibraryView, "library"),
    route("interview-templates/new/", site_views.LibraryNewView, "library_new"),
    route("interview-templates/<int:pk>/", site_views.LibraryEditView, "library_edit"),
    route("interview-templates/<int:pk>/copy/", site_views.LibraryCopyRowView, "library_copy"),
    route("interview-templates/<int:pk>/delete/", site_views.LibraryDeleteView, "library_delete"),
]

NAMESPACES = {"interviews": [path("t/<slug:slug>/", include(tournament_urls)), *site_urls]}
