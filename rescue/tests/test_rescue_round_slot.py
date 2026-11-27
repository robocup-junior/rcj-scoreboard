"""A Rescue round's run length: the form, the generator that sets it (#435)."""

from datetime import date

import pytest
from django.urls import reverse

from core.models import TournamentMembership
from core.tests.factories import TeamFactory, TournamentFactory
from rescue.models import RescueRound
from rescue.tests.factories import RescueMapFactory, RescueRoundFactory, RescueRunFactory
from rescue.tests.views_helpers import _member, _run_stage

pytestmark = pytest.mark.django_db


@pytest.fixture
def world(client):
    tournament = TournamentFactory(
        start_date=date(2026, 7, 17), end_date=date(2026, 7, 19), timezone="Asia/Tokyo"
    )
    stage = _run_stage(tournament)
    run = RescueRunFactory(stage=stage, team=TeamFactory(league=stage.league))
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))
    return tournament, stage, run


def schedule_url(tournament, stage):
    return reverse(
        "rescue:stage_schedule",
        kwargs={"slug": tournament.slug, "abbrev": stage.league.abbrev, "pk": stage.pk},
    )


def test_a_round_defaults_to_twelve_minutes_and_the_form_sets_it(client, world):
    tournament, _stage, _run = world
    assert RescueRoundFactory(tournament=tournament).slot_minutes == 12
    target = reverse("rescue:rounds", kwargs={"slug": tournament.slug})
    assert client.post(target, {"name": "Final", "slot_minutes": 20}).status_code == 302
    assert RescueRound.objects.get(tournament=tournament, name="Final").slot_minutes == 20
    assert client.post(target, {"name": "Bad", "slot_minutes": 0}).status_code == 400


def test_saving_a_generated_schedule_records_its_slot_length_on_its_rounds(client, world):
    tournament, stage, run = world
    rounds = [RescueRoundFactory(tournament=tournament) for _ in range(2)]
    untouched = RescueRoundFactory(tournament=tournament)
    response = client.post(
        schedule_url(tournament, stage),
        {
            "action": "generate",
            "teams": [run.team_id],
            "rounds": [r.pk for r in rounds],
            "fields_": [run.field_id],
            "maps": [run.map_id, RescueMapFactory(stage=stage).pk],
            "days": 2,
            "slot_minutes": 25,
            "small_break_multiplier": 3,
            "lunch_minutes": 90,
            "start_time": "2026-07-17T09:00",
            "schedule_mode": "scrambled",
        },
    )
    assert response.status_code == 302, response.context["generator_form"].errors
    assert client.post(schedule_url(tournament, stage), {"action": "execute"}).status_code == 302
    assert {r.slot_minutes for r in RescueRound.objects.filter(pk__in=[r.pk for r in rounds])} == {
        25
    }
    untouched.refresh_from_db()
    assert untouched.slot_minutes == 12
