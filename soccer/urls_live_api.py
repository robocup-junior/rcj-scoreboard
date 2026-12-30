"""The game controllers' API, mounted at /api/v1/live/."""

from django.urls import path

from soccer.api.live_feed import LiveEventsAPIView, LiveMatchesAPIView, LiveTeamAPIView

app_name = "live_api"

urlpatterns = [
    path("matches/", LiveMatchesAPIView.as_view(), name="matches"),
    path("teams/<int:pk>/", LiveTeamAPIView.as_view(), name="team"),
    path("events/", LiveEventsAPIView.as_view(), name="events"),
]
