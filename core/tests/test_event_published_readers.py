"""Published readers retain the published audience and Public choice until Publish."""

import pytest

from core import audience as aud
from core import audience_readers
from core.team_events.display import (
    events_for_staff,
    events_for_team,
    public_events,
    published_view,
)
from core.team_events.writes import publish_events, save_team_event
from core.tests.factories import TeamFactory
from core.tests.test_team_events_publish import make
from soccer.tests.factories import RefereeFactory

pytestmark = pytest.mark.django_db


def change(event, **values):
    data = {
        "name": event.name,
        "kind": event.kind,
        "categories": event.categories,
        "starts_at": event.starts_at,
        "ends_at": event.ends_at,
        "fields": list(event.fields.all()),
        "public": event.public,
        "status": event.status,
        "audience": audience_readers.effective(event),
    }
    save_team_event(event.tournament, {**data, **values}, event=event, confirm=True)
    event.refresh_from_db()
    return event


@pytest.mark.parametrize("initial", [False, True])
def test_public_choice_changes_only_at_publish(tournament, league, initial):
    team = TeamFactory(league=league)
    event = make(tournament, team, kind="interview", public=initial)
    publish_events(tournament, [event])
    change(event, public=not initial)

    assert bool(public_events(tournament)) is initial
    assert bool(events_for_team(team, public=True)) is initial

    publish_events(tournament, [event])
    assert bool(public_events(tournament)) is not initial
    assert bool(events_for_team(team, public=True)) is not initial


def test_team_retargeting_keeps_the_published_audience_and_displayed_scope(tournament, league):
    old, new = TeamFactory(league=league), TeamFactory(league=league)
    event = make(tournament, old, kind="interview")
    change(event, audience=aud.from_values([f"t:{old.pk}"], tournament))
    publish_events(tournament, [event])
    change(event, audience=aud.from_values([f"t:{new.pk}"], tournament))

    assert [row.pk for row in events_for_team(old, public=False)] == [event.pk]
    assert events_for_team(new, public=False) == []
    (view,) = published_view([event])
    assert aud.resolve(tournament, audience_readers.effective(view)).teams == {old.pk}
    assert [team.pk for team in view.teams.all()] == [old.pk]
    assert [team.pk for team in event.teams.all()] == [new.pk]

    publish_events(tournament, [event])
    assert events_for_team(old, public=False) == []
    assert [row.pk for row in events_for_team(new, public=False)] == [event.pk]


def test_referee_retargeting_keeps_the_published_personal_feed(tournament, league):
    team = TeamFactory(league=league)
    old, new = RefereeFactory(tournament=tournament), RefereeFactory(tournament=tournament)
    event = make(tournament, team, kind="briefing")
    change(event, audience=aud.from_values([f"r:{old.pk}"], tournament))
    publish_events(tournament, [event])
    change(event, audience=aud.from_values([f"r:{new.pk}"], tournament))

    def mine(referee, draft=False):
        return events_for_staff(tournament, referee_ids=[referee.pk], include_draft=draft)

    assert [row.pk for row in mine(old)] == [event.pk]
    assert mine(new) == []
    assert mine(old, draft=True) == []
    assert [row.pk for row in mine(new, draft=True)] == [event.pk]
    publish_events(tournament, [event])
    assert mine(old) == []
    assert [row.pk for row in mine(new)] == [event.pk]
