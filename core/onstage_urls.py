"""Tournament-scoped OnStage HTML URLs: its sport overview and People tool.

Mounted under ``/t/<slug:slug>/`` beside ``rescue.urls`` and ``soccer.urls``; OnStage has no
app of its own, its leagues use the shared pages.
"""

from core.models import League
from core.views.people import OnStagePeopleListView
from core.views.sport import SportOverviewView
from core.web.routes import route

app_name = "onstage"

urlpatterns = [
    route("onstage/", SportOverviewView, "landing", sport=League.Type.ONSTAGE),
    route("onstage/people/", OnStagePeopleListView, "people"),
]
