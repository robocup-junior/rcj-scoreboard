"""Personal venue feeds use published values while staff feeds retain working values."""

import datetime

import pytest

from core.ical.blocks import export_items
from core.ical.export import ExportRequest
from core.team_events.writes import publish_events
from core.tests.event_published_readers_helpers import change
from core.tests.factories import TeamFactory
from core.tests.team_events_publish_helpers import make

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("edit", ["name", "time", "cancelled"])
def test_team_venue_feed_waits_for_publication_but_staff_reads_working_values(
    tournament, league, edit
):
    team = TeamFactory(league=league)
    event = make(tournament, team, kind="lunch", name="Published lunch", public=True)
    event.teams.clear()
    event.leagues.set([league])
    publish_events(tournament, [event])
    published_start, published_end = event.starts_at, event.ends_at
    values = {
        "name": {"name": "Working lunch"},
        "time": {
            "starts_at": event.starts_at + datetime.timedelta(hours=1),
            "ends_at": event.ends_at + datetime.timedelta(hours=1),
        },
        "cancelled": {"status": event.Status.CANCELLED},
    }[edit]
    change(event, **values)

    def feed(scope):
        return export_items(ExportRequest(tournament, scope, team=team))

    (personal,) = feed("team")
    assert (personal.summary, personal.starts_at, personal.ends_at) == (
        "Published lunch",
        published_start,
        published_end,
    )
    staff = feed("event")
    if edit == "cancelled":
        assert staff == []
    else:
        assert [(row.summary, row.starts_at) for row in staff] == [(event.name, event.starts_at)]

    publish_events(tournament, [event])
    personal = feed("team")
    if edit == "cancelled":
        assert personal == []
    else:
        assert [(row.summary, row.starts_at) for row in personal] == [(event.name, event.starts_at)]


@pytest.mark.parametrize("initial", [False, True])
def test_info_venue_public_choice_waits_for_publish(tournament, league, initial):
    team = TeamFactory(league=league)
    event = make(tournament, team, kind="info", public=initial)
    event.teams.clear()
    event.leagues.set([league])
    publish_events(tournament, [event])
    change(event, public=not initial)
    request = ExportRequest(tournament, "team", team=team)
    assert bool(export_items(request)) is initial
    publish_events(tournament, [event])
    assert bool(export_items(request)) is not initial
