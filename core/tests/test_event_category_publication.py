"""Category-only edits use the same Publish and Discard boundary as names and times."""

import datetime

import pytest

from core.ical.export import ExportRequest
from core.ical.team_events import export_items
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


def test_category_only_edit_is_a_publishable_change(event):
    row, _team = event
    recategorize(row)
    assert row.publish_state == publish_state.CHANGED
    assert publish_state.differences(row) == ["category"]
    assert change_lines(row, datetime.UTC) == ["category changed"]
    current, published = discard_texts(row, datetime.UTC)
    assert "briefing" in current and "interview" in published


def test_secondary_category_edit_can_be_discarded(event):
    row, _team = event
    change(row, categories=["interview", "presentation"])
    assert publish_state.differences(row) == ["category"]
    assert published_view([row])[0].categories == ["interview"]
    assert discard_changes(row.tournament, row) == ["category"]
    row.refresh_from_db()
    assert row.categories == ["interview"]


@pytest.mark.parametrize("kind", ["briefing", "lunch"])
def test_category_edit_preserves_published_labels_and_notification_behavior(event, kind):
    row, team = event
    recategorize(row, kind)
    (view,) = published_view([row])
    assert view.kind == "interview" and view.categories == ["interview"]
    assert {item.scope for item in team_event_items(row.tournament)} == {("team", team.pk)}
    (item,) = export_items(ExportRequest(row.tournament, "team", team=team))
    assert item.categories[0] == "Interview"
    publish_events(row.tournament, [row])
    assert team_event_items(row.tournament) == []


def test_discard_restores_the_category_and_list(event):
    row, _team = event
    recategorize(row)
    assert discard_changes(row.tournament, row) == ["category"]
    row.refresh_from_db()
    assert row.kind == "interview" and row.categories == ["interview"]
    assert row.publish_state == publish_state.PUBLISHED


def test_legacy_snapshot_without_categories_keeps_its_working_fallback(event):
    row, _team = event
    snapshot = dict(row.published_snapshot)
    snapshot.pop("kind", None)
    snapshot.pop("categories", None)
    row.published_snapshot = snapshot
    row.save(update_fields=["published_snapshot"])
    recategorize(row)
    (view,) = published_view([row])
    assert view.kind == "briefing" and view.categories == ["briefing"]
    assert row.publish_state == publish_state.PUBLISHED
    assert discard_changes(row.tournament, row) == []
    change(row, name="A new published name")
    assert publish_state.differences(row) == ["name"]
    publish_events(row.tournament, [row])
    row.refresh_from_db()
    assert row.published_snapshot["kind"] == "briefing"
    assert row.published_snapshot["categories"] == ["briefing"]
