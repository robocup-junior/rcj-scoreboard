"""Proposed events warn about conflicts within their own batch."""

import datetime

import pytest

from core import audience
from core.models import TeamEvent
from core.team_events.service import TeamEventNeedsConfirmation
from core.team_events.writes import probe_items, save_team_events
from core.tests.factories import FieldFactory, TeamFactory, UserFactory

pytestmark = pytest.mark.django_db


def at(tournament, hour, minute=0):
    return datetime.datetime.combine(
        tournament.start_date, datetime.time(hour, minute), tzinfo=datetime.UTC
    )


@pytest.mark.parametrize("shared", ["team", "field", "staff"])
def test_batch_warns_about_its_own_proposals_before_writing(tournament, league, shared):
    team = TeamFactory(league=league)
    field = FieldFactory(tournament=tournament)
    data = {"name": "Interview", "kind": "interview", "place": "Room B"}
    if shared == "team":
        data["audience"] = audience.from_values([f"t:{team.pk}"], tournament)
    if shared == "staff":
        data["staff_users"] = [UserFactory()]
    items = [
        {
            "start": at(tournament, 10, minute),
            "end": at(tournament, 10, minute + 20),
            "tables": [field] if shared == "field" else [],
        }
        for minute in (0, 10)
    ]
    marks = probe_items(tournament, data, items)
    assert all(marks.values())
    with pytest.raises(TeamEventNeedsConfirmation):
        save_team_events(tournament, data, items)
    assert not TeamEvent.objects.exists()
    assert len(save_team_events(tournament, data, items, confirm=True)) == 2


def test_adjacent_batch_items_do_not_need_confirmation(tournament, league):
    team = TeamFactory(league=league)
    data = {
        "name": "Interview",
        "kind": "interview",
        "place": "Room B",
        "audience": audience.from_values([f"t:{team.pk}"], tournament),
    }
    items = [
        {"start": at(tournament, 10, n), "end": at(tournament, 10, n + 10), "tables": []}
        for n in (0, 10)
    ]
    assert len(save_team_events(tournament, data, items)) == 2
