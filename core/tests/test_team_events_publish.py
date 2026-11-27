"""P-C19: the publish state of events: draft, published, changed since; Public; the snapshot."""

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from core.fields.locations import room
from core.models import TeamEvent
from core.publish import state as publish_state
from core.team_events.display import events_for_team, public_events
from core.team_events.notify import team_event_items
from core.team_events.writes import publish_events, save_team_event
from core.tests.factories import FieldFactory, LeagueFactory, TeamFactory
from tests.helpers import publish_keys

pytestmark = pytest.mark.django_db


def at(tournament, hour, minute=0):
    return datetime.datetime.combine(
        tournament.start_date, datetime.time(hour, minute), tzinfo=datetime.UTC
    )


def make(tournament, team, **fields):
    row = TeamEvent.objects.create(
        tournament=tournament,
        name=fields.pop("name", "Briefing"),
        starts_at=at(tournament, 10),
        ends_at=at(tournament, 10, 30),
        **fields,
    )
    row.fields.set([room(tournament, "Room B")])
    row.teams.set([team])
    return row


@pytest.fixture
def team(league):
    return TeamFactory(league=league, name="Alpha")


def test_states_draft_published_changed(tournament, team):
    row = make(tournament, team, kind="briefing")
    assert row.publish_state == publish_state.DRAFT and row.published_snapshot is None
    publish_events(tournament, [row])
    row.refresh_from_db()
    assert row.publish_state == publish_state.PUBLISHED
    assert row.published_snapshot["tables"] == sorted(row.field_ids)
    row.starts_at = at(tournament, 11)
    row.ends_at = at(tournament, 11, 30)
    row.save()
    assert row.publish_state == publish_state.CHANGED
    assert publish_state.differences(row) == ["start", "end"]
    publish_events(tournament, [row])
    row.refresh_from_db()
    assert row.publish_state == publish_state.PUBLISHED


def test_a_moved_published_briefing_is_told_only_at_publish(tournament, team):
    row = make(tournament, team, kind="interview")
    publish_events(tournament, [row])
    row.refresh_from_db()
    before = {i.fp["start"] for i in team_event_items(tournament)}
    row.starts_at, row.ends_at = at(tournament, 12), at(tournament, 12, 30)
    row.save()
    assert {i.fp["start"] for i in team_event_items(tournament)} == before
    publish_events(tournament, [row])
    assert {i.fp["start"] for i in team_event_items(tournament)} != before


def test_teams_see_the_published_values_until_the_next_publish(tournament, team):
    row = make(tournament, team, kind="interview", name="Old name")
    publish_events(tournament, [row])
    row.refresh_from_db()
    row.name = "New name"
    row.save()
    assert [e.name for e in events_for_team(team, public=False)] == ["Old name"]
    publish_events(tournament, [row])
    assert [e.name for e in events_for_team(team, public=False)] == ["New name"]


def test_a_draft_is_seen_by_nobody_outside_the_organizers(tournament, team):
    make(tournament, team, kind="interview", public=True)
    assert events_for_team(team, public=False) == [] and public_events(tournament) == []


def test_public_lunch_is_public_and_a_briefing_is_not(tournament, team):
    lunch = make(tournament, team, kind="interview", name="Jury talk")  # category default: public
    briefing = make(tournament, team, kind="briefing", name="Referees")
    assert lunch.public and not briefing.public
    publish_events(tournament, [lunch, briefing])
    assert [e.name for e in public_events(tournament)] == ["Jury talk"]
    assert {e.name for e in events_for_team(team, public=False, include_venue=True)} == {
        "Jury talk",
        "Referees",
    }
    assert [e.name for e in events_for_team(team, public=True)] == ["Jury talk"]


def test_publishing_needs_a_place_or_a_table(tournament, team):
    nowhere = make(tournament, team, kind="interview")
    nowhere.fields.clear()
    nowhere.save()
    from core.team_events.service import TeamEventError

    with pytest.raises(TeamEventError):
        publish_events(tournament, [nowhere])
    table = FieldFactory(tournament=tournament)
    nowhere.fields.set([table])
    publish_events(tournament, [nowhere])


def test_unpublish_takes_it_back_to_draft(tournament, team):
    row = make(tournament, team, kind="interview")
    publish_events(tournament, [row])
    publish_events(tournament, [row], "unpublish")
    row.refresh_from_db()
    assert row.is_draft and row.published_snapshot is None


def test_adding_a_team_tells_that_team_only_at_publish(tournament, team, league):
    row = make(tournament, team, kind="interview")
    publish_events(tournament, [row])
    row.refresh_from_db()
    other = TeamFactory(league=LeagueFactory(tournament=tournament), name="Beta")
    row.teams.add(other)
    assert {i.scope for i in team_event_items(tournament)} == {("team", team.pk)}
    publish_events(tournament, [row])
    assert {i.scope for i in team_event_items(tournament)} == {
        ("team", team.pk),
        ("team", other.pk),
    }


def test_the_calendar_marks_the_state_and_the_publish_page_lists_changes(
    host_client, tournament, team
):
    row = make(tournament, team, kind="interview")
    publish_events(tournament, [row])
    row.refresh_from_db()
    row.name = "Renamed"
    row.save()
    data = host_client.get(
        reverse("tournament:calendar_data", kwargs={"slug": tournament.slug})
    ).json()
    assert next(e for e in data["events"] if e["id"] == row.pk)["pub"] == "changed"
    response = host_client.get(
        reverse("tournament:team_event_publish", kwargs={"slug": tournament.slug})
    )
    assert publish_keys(response) == [f"event:{row.pk}"]
    preview = host_client.get(
        reverse("tournament:calendar_publish_preview", kwargs={"slug": tournament.slug}),
        {"items": f"event:{row.pk}"},
    ).json()
    assert preview["items"][0]["what"].startswith("changed: renamed")


def test_save_through_the_service_keeps_published_state(tournament, team):
    row = make(tournament, team, kind="interview")
    publish_events(tournament, [row])
    row.refresh_from_db()
    assert row.published_at <= timezone.now()
    data = {
        "name": "Moved",
        "starts_at": at(tournament, 13),
        "ends_at": at(tournament, 13, 30),
        "fields": list(row.fields.all()),
        "teams": [team],
    }
    save_team_event(tournament, data, event=row, confirm=True)
    row.refresh_from_db()
    assert row.publish_state == publish_state.CHANGED
