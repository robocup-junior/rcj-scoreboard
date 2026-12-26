"""Category-only edits use the same Publish and Discard boundary as names and times."""

import datetime

import pytest

from core.ical.export import ExportRequest
from core.ical.providers import export_team_event_items as export_items
from core.publish import state as publish_state
from core.team_events.display import published_view
from core.team_events.notify import team_event_items
from core.team_events.writes import change_lines, discard_changes, discard_texts, publish_events
from core.tests.event_published_readers_helpers import change
from core.tests.factories import TeamFactory
from core.tests.team_events_publish_helpers import make

pytestmark = pytest.mark.django_db


@pytest.fixture
def event(tournament, league):
    team = TeamFactory(league=league)
    row = make(tournament, team, kind="interview")
    row.teams.clear()
    row.leagues.set([league])
    publish_events(tournament, [row])
    row.refresh_from_db()
    return row, team


def recategorize(event, kind="briefing"):
    return change(event, kind=kind, categories=[kind])


def test_category_only_edits_use_the_publish_and_discard_boundary(event):
    """One scenario: each facet builds on the rows the one before made, and a world rebuilt per facet costs more than the asserts."""
    row, team = event
    # A secondary category edit is a difference and can be discarded.
    change(row, categories=["interview", "presentation"])
    assert publish_state.differences(row) == ["category"]
    assert published_view([row])[0].categories == ["interview"]
    assert discard_changes(row.tournament, row) == ["category"]
    row.refresh_from_db()
    assert row.categories == ["interview"]
    # A category-only edit is a publishable change that keeps the published labels and the
    # notification behaviour until it is published.
    recategorize(row)
    assert row.publish_state == publish_state.CHANGED
    assert publish_state.differences(row) == ["category"]
    assert change_lines(row, datetime.UTC) == ["category changed"]
    current, published = discard_texts(row, datetime.UTC)
    assert "briefing" in current and "interview" in published
    (view,) = published_view([row])
    assert view.kind == "interview" and view.categories == ["interview"]
    assert {item.scope for item in team_event_items(row.tournament)} == {("team", team.pk)}
    (item,) = export_items(ExportRequest(row.tournament, "team", team=team))
    assert item.categories[0] == "Interview"
    # Discard restores the category and the list.
    assert discard_changes(row.tournament, row) == ["category"]
    row.refresh_from_db()
    assert row.kind == "interview" and row.categories == ["interview"]
    assert row.publish_state == publish_state.PUBLISHED
    recategorize(row)
    publish_events(row.tournament, [row])
    assert team_event_items(row.tournament) == []
    # A legacy snapshot without categories keeps its working fallback.
    row.refresh_from_db()
    snapshot = dict(row.published_snapshot)
    snapshot.pop("kind", None)
    snapshot.pop("categories", None)
    row.published_snapshot = snapshot
    row.save(update_fields=["published_snapshot"])
    recategorize(row, "lunch")
    (view,) = published_view([row])
    assert view.kind == "lunch" and view.categories == ["lunch"]
    assert row.publish_state == publish_state.PUBLISHED
    assert discard_changes(row.tournament, row) == []
    change(row, name="A new published name")
    assert publish_state.differences(row) == ["name"]
    publish_events(row.tournament, [row])
    row.refresh_from_db()
    assert row.published_snapshot["kind"] == "lunch"
    assert row.published_snapshot["categories"] == ["lunch"]
