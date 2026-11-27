"""The interviewer pages (``Cap.INTERVIEW_SCORE``): My interviews and the score form."""

from django.urls import path

from interviews import score_views

_SCORE = "interviews/<int:pk>/teams/<int:team_pk>/score/"

urlpatterns = [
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
