"""The game controllers' API, mounted at /api/v1/live/."""

from django.urls import path

from soccer.api.live_feed import LiveEventsAPIView, LiveMatchesAPIView

app_name = "live_api"

urlpatterns = [
    path("matches/", LiveMatchesAPIView.as_view(), name="matches"),
    path("events/", LiveEventsAPIView.as_view(), name="events"),
]
