"""Proposed events warn about conflicts within their own batch."""

import datetime

import pytest

from core.audience import Audience
from core.models import TeamEvent
from core.team_events.service import TeamEventNeedsConfirmation
from core.team_events.writes import probe_items, save_team_events
from core.tests.factories import FieldFactory, TeamFactory, UserFactory
from tests.helpers import scope_audience

pytestmark = pytest.mark.django_db


def at(tournament, hour, minute=0):
    return datetime.datetime.combine(
        tournament.start_date, datetime.time(hour, minute), tzinfo=datetime.UTC
    )


def test_batch_warns_about_its_own_proposals_before_writing(tournament, league):
    for shared in ("team", "field", "staff"):
        team = TeamFactory(league=league)
        field = FieldFactory(tournament=tournament)
        audience = Audience(
            sections=scope_audience(teams=[team]).sections if shared == "team" else (),
            people=(UserFactory().pk,) if shared == "staff" else (),
        )
        data = {"name": "Interview", "kind": "interview", "audience": audience}
        items = [
            {
                "start": at(tournament, 10, minute),
                "end": at(tournament, 10, minute + 20),
                "tables": [field] if shared == "field" else [],
            }
            for minute in (0, 10)
        ]
        marks = probe_items(tournament, data, items)
        assert all(marks.values()), shared
        with pytest.raises(TeamEventNeedsConfirmation):
            save_team_events(tournament, data, items)
        assert not TeamEvent.objects.exists(), shared
        assert len(save_team_events(tournament, data, items, confirm=True)) == 2
        TeamEvent.objects.all().delete()
        # Back to back they do not conflict.
        items[1]["start"], items[1]["end"] = items[0]["end"], at(tournament, 10, 40)
        assert len(save_team_events(tournament, data, items)) == 2, shared
        TeamEvent.objects.all().delete()
