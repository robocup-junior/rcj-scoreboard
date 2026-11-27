"""Tournament-scoped OnStage HTML URLs: its sport overview and People tool.

Mounted under ``/t/<slug:slug>/`` beside ``rescue.urls`` and ``soccer.urls``; OnStage has no
app of its own, its leagues use the shared pages.
"""

from django.urls import path

from core.models import League
from core.views.people import OnStagePeopleListView
from core.views.sport import SportOverviewView

app_name = "onstage"

urlpatterns = [
    path("onstage/", SportOverviewView.as_view(sport=League.Type.ONSTAGE), name="landing"),
    path("onstage/people/", OnStagePeopleListView.as_view(), name="people"),
]
