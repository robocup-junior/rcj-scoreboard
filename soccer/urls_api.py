"""Token-authenticated referee API, mounted at /api/v1/soccer/."""

from core.web.routes import route
from soccer.api import views

app_name = "soccer_api"

urlpatterns = [
    route("match/", views.MatchDetailAPIView, "match_detail"),
    route("match/conditions/", views.MatchConditionsAPIView, "match_conditions"),
    route("match/result/", views.MatchResultAPIView, "match_result"),
]
