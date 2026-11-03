"""PostgreSQL: a team event save and the schedule writers serialise on the tournament lock (#435 E3).

The main thread holds the tournament row lock, as an event save does. Auto-place and a manual
schedule change, in a second thread, wait behind it and then see the event: they run wholly
before the save or wholly after it. Synced on ``pg_locks``, not on sleeps.
"""

import pytest
from django.db import connection

from core.models import TeamEvent
from core.team_events import save_team_event
from core.tests.factories import TeamFactory
from core.tests.test_archive_under_lock_pg import race
from soccer.models import Match
from soccer.schedule_changes import ScheduleChange, ScheduleChangeError, change_schedule
from soccer.scheduling import autoplace_stage
from soccer.tests.scheduling_helpers import at, open_field, pending_match, scheduled_match, slot_25

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.skipif(connection.vendor != "postgresql", reason="SQLite ignores row locks."),
]


def _save_event(tournament, team):
    def write():
        save_team_event(
            tournament,
            {
                "name": "Interview",
                "kind": "interview",
                "starts_at": at(tournament, 9),
                "ends_at": at(tournament, 9, 25),
                "place": "Room B",
                "field": None,
                "leagues": [],
                "teams": [team],
                "staff_referees": [],
                "staff_users": [],
                "staff": "",
                "visibility": "internal",
                "reminder_lead_minutes": None,
            },
            confirm=True,
        )

    return write


def test_auto_place_waits_for_an_event_being_saved_and_then_honours_it(tournament, league, stage):
    slot_25(tournament)
    template = tournament.schedule_template
    template.rest_free_slots = 0
    template.save()
    open_field(tournament)
    team = TeamFactory(league=league)
    match = pending_match(stage, home_team=team, away_team=TeamFactory(league=league))
    race(
        tournament,
        lambda: autoplace_stage(stage, n_referees_per_match=0),
        archive=False,
        while_blocked=_save_event(tournament, team),
    )
    assert TeamEvent.objects.count() == 1
    assert Match.objects.get(pk=match.pk).scheduled_start == at(tournament, 9, 25)


def test_a_manual_change_waits_for_an_event_being_saved_and_then_asks_to_confirm(
    tournament, league, stage
):
    slot_25(tournament)
    pitch = open_field(tournament)
    team = TeamFactory(league=league)
    match = scheduled_match(
        stage,
        field=pitch,
        start=at(tournament, 11),
        home_team=team,
        away_team=TeamFactory(league=league),
    )
    change = ScheduleChange(match, match.version, at(tournament, 9, 5), pitch)

    def move():
        try:
            change_schedule([change])
        except ScheduleChangeError as error:
            return error

    error = race(tournament, move, archive=False, while_blocked=_save_event(tournament, team))
    assert isinstance(error, ScheduleChangeError) and error.needs_confirm
    assert Match.objects.get(pk=match.pk).scheduled_start == at(tournament, 11)
