"""The organizer pages of the interviews (``Cap.INTERVIEWS_CONFIGURE``), per tournament."""

from django.urls import path

from interviews import assignment_views, editor_views, hub, schedule_views, team_views

urlpatterns = [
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
]
