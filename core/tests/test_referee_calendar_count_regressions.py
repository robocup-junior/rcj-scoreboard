"""Count-calendar shift labels keep their day and their actual busy intervals."""

import datetime as dt
import json
import re
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from django.urls import reverse

from core.models import PersonAvailability
from core.tests.factories import (
    FieldFactory,
    LeagueFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
)
from soccer.tests.factories import MatchFactory, MatchRefereeFactory, RefereeFactory
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db


def local(world, day, hour, minute=0):
    return dt.datetime.combine(
        world.tournament.start_date + dt.timedelta(days=day),
        dt.time(hour, minute),
        tzinfo=ZoneInfo(world.tournament.timezone),
    )


@pytest.fixture
def world(client):
    tournament = TournamentFactory(
        timezone="Europe/Bratislava", start_date=dt.date(2030, 3, 14), end_date=dt.date(2030, 3, 15)
    )
    league = LeagueFactory(tournament=tournament)
    anna = RefereeFactory(
        tournament=tournament, person__first_name="Anna", person__last_name="Berg"
    )
    jonas = RefereeFactory(
        tournament=tournament, person__first_name="Jonas", person__last_name="Mayer"
    )
    result = SimpleNamespace(
        tournament=tournament,
        stage=StageFactory(league=league, status="open"),
        field=FieldFactory(tournament=tournament),
        home=TeamFactory(league=league),
        away=TeamFactory(league=league),
        anna=anna,
        jonas=jonas,
        client=client,
    )
    for referee in (anna, jonas):
        for day in (0, 1):
            PersonAvailability.objects.create(
                person=referee.person,
                starts_at=local(result, day, 8),
                ends_at=local(result, day, 12),
            )
    client.force_login(make_caller("host", tournament))
    return result


def shift(world, referee, *, day, hour, minute=0):
    match = MatchFactory(
        stage=world.stage,
        home_team=world.home,
        away_team=world.away,
        field=world.field,
        scheduled_start=local(world, day, hour, minute),
        duration=dt.timedelta(minutes=30),
    )
    MatchRefereeFactory(match=match, referee=referee)


def count_data(world):
    response = world.client.get(
        reverse("tournament:calendar", kwargs={"slug": world.tournament.slug}),
        {"by": "people", "mode": "count"},
    )
    assert response.status_code == 200
    embedded = re.search(
        r'<script id="cal-data" type="application/json">(.*?)</script>',
        response.content.decode(),
        re.S,
    )
    assert embedded is not None
    return json.loads(embedded.group(1))


def block_at(world, data, day, minute):
    date = (world.tournament.start_date + dt.timedelta(days=day)).isoformat()
    return next(
        event
        for event in data["events"]
        if any(
            segment["day"] == date and segment["start"] <= minute < segment["end"]
            for segment in event["segments"]
        )
    )


@pytest.mark.parametrize("shift_day", [0, 1])
def test_count_calendar_marks_a_shift_only_on_its_actual_day(world, shift_day):
    shift(world, world.anna, day=shift_day, hour=10)
    data = count_data(world)
    assigned = block_at(world, data, shift_day, 10 * 60 + 15)
    other = block_at(world, data, 1 - shift_day, 10 * 60 + 15)
    assert assigned["name"] == other["name"] == "2"
    assert assigned["kindLabel"] == "2 available · 1 on a shift: Anna Berg"
    assert other["kindLabel"] == "2 available"


@pytest.mark.parametrize(
    "minute,busy", [(540, False), (600, True), (629, True), (630, False), (660, False)]
)
def test_short_shift_changes_labels_only_inside_its_half_open_interval(world, minute, busy):
    shift(world, world.anna, day=0, hour=10)
    event = block_at(world, count_data(world), 0, minute)
    assert event["name"] == "2"  # A referee on shift still counts as available.
    expected = "2 available · 1 on a shift: Anna Berg" if busy else "2 available"
    assert event["kindLabel"] == expected


def test_adjacent_shifts_with_different_busy_referees_remain_distinct(world):
    shift(world, world.anna, day=0, hour=10)
    shift(world, world.jonas, day=0, hour=10, minute=30)
    data = count_data(world)
    anna = block_at(world, data, 0, 615)
    jonas = block_at(world, data, 0, 645)
    assert anna["name"] == jonas["name"] == "2"
    assert anna["kindLabel"] == "2 available · 1 on a shift: Anna Berg"
    assert jonas["kindLabel"] == "2 available · 1 on a shift: Jonas Mayer"
    assert anna["segments"][0]["end"] == jonas["segments"][0]["start"] == 630


def test_no_shift_counts_stay_correct_on_both_days(world):
    data = count_data(world)
    for day in (0, 1):
        assert block_at(world, data, day, 420)["kindLabel"] == "0 available"
        assert block_at(world, data, day, 540)["kindLabel"] == "2 available"
        assert block_at(world, data, day, 780)["kindLabel"] == "0 available"
