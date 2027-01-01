"""Token-authenticated referee API, mounted at /api/v1/soccer/."""

from django.urls import path

from soccer.api import views

app_name = "soccer_api"

urlpatterns = [
    path("match/", views.MatchDetailAPIView.as_view(), name="match_detail"),
    path("match/conditions/", views.MatchConditionsAPIView.as_view(), name="match_conditions"),
    path("match/events/", views.MatchEventsAPIView.as_view(), name="match_events"),
    path("match/result/", views.MatchResultAPIView.as_view(), name="match_result"),
]
