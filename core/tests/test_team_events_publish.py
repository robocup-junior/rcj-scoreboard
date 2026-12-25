"""P-C19: the publish state of events: draft, published, changed since; Public; the snapshot."""

import pytest
from django.urls import reverse
from django.utils import timezone

from core.publish import state as publish_state
from core.team_events.display import events_for_team, public_events
from core.team_events.notify import team_event_items
from core.team_events.writes import publish_events, save_team_event
from core.tests.factories import LeagueFactory, TeamFactory
from core.tests.team_events_publish_helpers import at, make
from core.tests.team_events_publish_helpers import team as team
from tests.helpers import publish_keys, scope_audience

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]


def test_an_events_publish_life_from_draft_to_changed_and_back(
    host_client, tournament, team, league
):
    row = make(tournament, team, kind="interview", name="Old name", public=True)
    # A draft is seen by nobody outside the organizers.
    assert row.publish_state == publish_state.DRAFT and row.published_snapshot is None
    assert events_for_team(team, public=False) == [] and public_events(tournament) == []
    publish_events(tournament, [row])
    row.refresh_from_db()
    assert row.publish_state == publish_state.PUBLISHED
    assert row.published_snapshot["tables"] == sorted(row.field_ids)
    assert row.published_at <= timezone.now()

    # A moved published event is told only at publish.
    before = {i.fp["start"] for i in team_event_items(tournament)}
    row.starts_at = at(tournament, 11)
    row.ends_at = at(tournament, 11, 30)
    row.save()
    assert row.publish_state == publish_state.CHANGED
    assert publish_state.differences(row) == ["start", "end"]
    assert {i.fp["start"] for i in team_event_items(tournament)} == before
    # Teams see the published values until the next publish.
    row.name = "New name"
    row.save()
    assert [e.name for e in events_for_team(team, public=False)] == ["Old name"]
    publish_events(tournament, [row])
    row.refresh_from_db()
    assert row.publish_state == publish_state.PUBLISHED
    assert [e.name for e in events_for_team(team, public=False)] == ["New name"]
    assert {i.fp["start"] for i in team_event_items(tournament)} != before

    # Adding a team tells that team only at publish.
    other = TeamFactory(league=LeagueFactory(tournament=tournament), name="Beta")
    row.teams.add(other)
    assert {i.scope for i in team_event_items(tournament)} == {("team", team.pk)}
    publish_events(tournament, [row])
    assert {i.scope for i in team_event_items(tournament)} == {
        ("team", team.pk),
        ("team", other.pk),
    }
    row.refresh_from_db()

    # Saving through the service keeps the published state; the calendar marks it and the publish
    # page lists the change.
    data = {
        "name": "Moved",
        "starts_at": at(tournament, 13),
        "ends_at": at(tournament, 13, 30),
        "fields": list(row.fields.all()),
        "audience": scope_audience(teams=[team]),
    }
    save_team_event(tournament, data, event=row, confirm=True)
    row.refresh_from_db()
    assert row.publish_state == publish_state.CHANGED
    calendar = host_client.get(
        reverse("tournament:calendar_data", kwargs={"slug": tournament.slug})
    ).json()
    assert next(e for e in calendar["events"] if e["id"] == row.pk)["pub"] == "changed"
    page = host_client.get(
        reverse("tournament:team_event_publish", kwargs={"slug": tournament.slug})
    )
    assert publish_keys(page) == [f"event:{row.pk}"]
    preview = host_client.get(
        reverse("tournament:calendar_publish_preview", kwargs={"slug": tournament.slug}),
        {"items": f"event:{row.pk}"},
    ).json()
    what = preview["items"][0]["what"]
    assert what.startswith("changed:") and "renamed" in what
    publish_events(tournament, [row])
    row.refresh_from_db()

    # Unpublish takes it back to draft.
    publish_events(tournament, [row], "unpublish")
    row.refresh_from_db()
    assert row.is_draft and row.published_snapshot is None


@pytest.mark.sweep
def test_the_category_default_makes_an_interview_public_and_a_briefing_not(tournament, team):
    interview = make(tournament, team, kind="interview", name="Jury talk")
    briefing = make(tournament, team, kind="briefing", name="Referees")
    assert interview.public and not briefing.public
    publish_events(tournament, [interview, briefing])
    assert [e.name for e in public_events(tournament)] == ["Jury talk"]
    assert {e.name for e in events_for_team(team, public=False)} == {
        "Jury talk",
        "Referees",
    }
    assert [e.name for e in events_for_team(team, public=True)] == ["Jury talk"]
