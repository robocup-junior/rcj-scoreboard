"""Calendar write regression using the ordinary scheduling paths."""

import datetime

import pytest

from core.tests.factories import LeagueFactory, StageFactory
from soccer.calendar import moves as calendar_moves
from soccer.models import LeagueScheduleOverrides
from soccer.schedule.changes import change_schedule, swap_changes
from soccer.schedule.timing import effective_match_duration
from soccer.tests.calendar_moves_helpers import api, post, swap_payload, undone
from soccer.tests.scheduling_helpers import at, open_field, scheduled_match

pytestmark = pytest.mark.django_db


def test_swapping_inherited_slots_exchanges_effective_durations(host_client, tournament, league):
    template = tournament.schedule_template
    template.rest_threshold_minutes = 0
    template.grid_anchor = datetime.time(9)
    template.save()
    other = LeagueFactory(tournament=tournament)
    LeagueScheduleOverrides.objects.create(
        league=league, match_duration=datetime.timedelta(minutes=40)
    )
    LeagueScheduleOverrides.objects.create(
        league=other, match_duration=datetime.timedelta(minutes=20)
    )
    f1, f2 = open_field(tournament), open_field(tournament)
    a = scheduled_match(
        StageFactory(league=league), field=f1, start=at(tournament, 9), duration=None
    )
    other_stage = StageFactory(league=other)
    b = scheduled_match(
        other_stage, sequence=1, field=f2, start=at(tournament, 10, 20), duration=None
    )
    scheduled_match(other_stage, sequence=2, field=f2, start=at(tournament, 10, 40), duration=None)

    def swap(interface):
        if interface == "service":
            change_schedule(swap_changes(a, b))
        else:
            changes = swap_changes(a, b)
            verdict = calendar_moves.evaluate(changes)
            assert not verdict.refused, verdict.refused
            payload = swap_payload(a, b)
            asked = post(host_client, api("calendar_swap", tournament), payload)
            assert asked.status_code == 409, asked.content
            confirmed = post(
                host_client,
                api("calendar_swap", tournament),
                {
                    **payload,
                    "confirm": {
                        "swap": True,
                        "kinds": asked.json()["kinds"],
                        "accepted": asked.json()["accepted"],
                    },
                },
            )
            assert confirmed.status_code == 200, confirmed.content
        a.refresh_from_db()
        b.refresh_from_db()
        assert effective_match_duration(a) == datetime.timedelta(minutes=20)
        assert effective_match_duration(b) == datetime.timedelta(minutes=40)
        assert a.scheduled_start == at(tournament, 10, 20) and b.scheduled_start == at(
            tournament, 9
        )

    for interface in ("service", "calendar"):
        with undone():
            swap(interface)
        a.refresh_from_db()
        b.refresh_from_db()
