"""Personal venue feeds use published values while staff feeds retain working values."""

import datetime

import pytest

from core.ical.export import ExportRequest
from core.ical.items import collect_items
from core.team_events.writes import publish_events
from core.tests.event_published_readers_helpers import change
from core.tests.factories import TeamFactory
from core.tests.team_events_publish_helpers import make

pytestmark = pytest.mark.django_db


@pytest.mark.sweep  # every line it runs is covered by the other tests of the file's area
def test_a_team_venue_feed_waits_for_publication_but_staff_reads_working_values(tournament, league):
    """One scenario: each facet builds on the rows the one before made, and a world rebuilt per facet costs more than the asserts."""
    team = TeamFactory(league=league)

    def feed(scope):
        return collect_items(ExportRequest(tournament, scope, team=team))

    def personal(name):
        return [row for row in feed("team") if row.summary == name]

    lunch = make(tournament, team, kind="lunch", name="Published lunch", public=True)
    lunch.teams.clear()
    lunch.leagues.set([league])
    publish_events(tournament, [lunch])
    published_start, published_end = lunch.starts_at, lunch.ends_at
    # A new name and time wait for publication in the personal feed; staff read them at once.
    change(
        lunch,
        name="Working lunch",
        starts_at=lunch.starts_at + datetime.timedelta(hours=1),
        ends_at=lunch.ends_at + datetime.timedelta(hours=1),
    )
    (row,) = personal("Published lunch")
    assert (row.starts_at, row.ends_at) == (published_start, published_end)
    assert not personal("Working lunch")
    assert [(r.summary, r.starts_at) for r in feed("event") if "unch" in r.summary] == [
        ("Working lunch", lunch.starts_at)
    ]
    publish_events(tournament, [lunch])
    assert [(r.summary, r.starts_at) for r in personal("Working lunch")] == [
        ("Working lunch", lunch.starts_at)
    ]
    # A cancellation waits too.
    change(lunch, status=lunch.Status.CANCELLED)
    assert personal("Working lunch")
    assert not [r for r in feed("event") if r.summary == "Working lunch"]
    publish_events(tournament, [lunch])
    assert not personal("Working lunch")

    # The public choice of an info venue waits for publish, in both directions.
    info = make(tournament, team, kind="info", name="Venue info", public=False)
    info.teams.clear()
    info.leagues.set([league])
    publish_events(tournament, [info])
    change(info, public=True)
    assert not personal("Venue info")
    publish_events(tournament, [info])
    assert personal("Venue info")
    change(info, public=False)
    assert personal("Venue info")
    publish_events(tournament, [info])
    assert not personal("Venue info")
