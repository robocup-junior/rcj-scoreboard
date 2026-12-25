"""Published readers retain the published audience and Public choice until Publish."""

import pytest

from core.audience import Audience, Directory, effective
from core.team_events.display import (
    events_for_staff,
    events_for_team,
    public_events,
    published_view,
)
from core.team_events.writes import publish_events
from core.tests.event_published_readers_helpers import replan
from core.tests.factories import TeamFactory
from core.tests.team_events_publish_helpers import make
from soccer.tests.factories import RefereeFactory

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]


def test_public_choice_changes_only_at_publish(tournament, league):
    """One scenario: each facet builds on the rows the one before made, and a world rebuilt per facet costs more than the asserts."""
    team = TeamFactory(league=league)
    event = make(tournament, team, kind="interview", public=False)
    publish_events(tournament, [event])

    def public():
        return (
            event.pk in [row.pk for row in public_events(tournament)],
            event.pk in [row.pk for row in events_for_team(team, public=True)],
        )

    replan(event, public=True)
    assert public() == (False, False)
    publish_events(tournament, [event])
    assert public() == (True, True)
    replan(event, public=False)
    assert public() == (True, True)
    publish_events(tournament, [event])
    assert public() == (False, False)


def test_team_retargeting_keeps_the_published_audience_and_displayed_scope(tournament, league):
    """One scenario: each facet builds on the rows the one before made, and a world rebuilt per facet costs more than the asserts."""
    old, new = TeamFactory(league=league), TeamFactory(league=league)
    event = make(tournament, old, kind="interview")
    replan(event, audience=Audience.from_values([f"t:{old.pk}"], Directory(tournament)))
    publish_events(tournament, [event])
    replan(event, audience=Audience.from_values([f"t:{new.pk}"], Directory(tournament)))

    assert [row.pk for row in events_for_team(old, public=False)] == [event.pk]
    assert events_for_team(new, public=False) == []
    (view,) = published_view([event])
    assert effective(view).reached(Directory(tournament)).teams == {old.pk}
    assert [team.pk for team in view.teams.all()] == [old.pk]
    assert [team.pk for team in event.teams.all()] == [new.pk]

    publish_events(tournament, [event])
    assert events_for_team(old, public=False) == []
    assert [row.pk for row in events_for_team(new, public=False)] == [event.pk]


def test_referee_retargeting_keeps_the_published_personal_feed(tournament, league):
    """One scenario: each facet builds on the rows the one before made, and a world rebuilt per facet costs more than the asserts."""
    team = TeamFactory(league=league)
    old, new = RefereeFactory(tournament=tournament), RefereeFactory(tournament=tournament)
    event = make(tournament, team, kind="briefing")
    replan(event, audience=Audience.from_values([f"r:{old.pk}"], Directory(tournament)))
    publish_events(tournament, [event])
    replan(event, audience=Audience.from_values([f"r:{new.pk}"], Directory(tournament)))

    def mine(referee, draft=False):
        return events_for_staff(tournament, referee_ids=[referee.pk], include_draft=draft)

    assert [row.pk for row in mine(old)] == [event.pk]
    assert mine(new) == []
    assert mine(old, draft=True) == []
    assert [row.pk for row in mine(new, draft=True)] == [event.pk]
    publish_events(tournament, [event])
    assert mine(old) == []
    assert [row.pk for row in mine(new)] == [event.pk]
