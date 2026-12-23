"""Ordinary events use the same Try-to-avoid second pass as venue blocks."""

import datetime

import pytest

from core.tests.factories import TeamFactory
from soccer.models import FieldAvailability
from soccer.schedule.autoplace import autoplace_stage, predict_autoplace
from soccer.tests.calendar_moves_helpers import run_variants
from soccer.tests.scheduling_helpers import at, pending_match
from soccer.tests.team_event_scheduling_helpers import event, start_of
from soccer.tests.team_event_scheduling_helpers import setup as setup

pytestmark = pytest.mark.django_db


def _ordinary_event_respects_its_scheduling_label_in_both_passes(setup, scope, scheduling):
    tournament, league, stage, pitch, team = setup
    FieldAvailability.objects.filter(field=pitch).delete()
    FieldAvailability.objects.create(
        field=pitch,
        date=tournament.start_date,
        starts_at=datetime.time(9),
        ends_at=datetime.time(9, 25),
    )
    event(
        tournament,
        (9, 0),
        (9, 25),
        teams=[team] if scope == "team" else [],
        field=pitch if scope == "field" else None,
        name="Ordinary interview",
        scheduling=scheduling,
    )
    match = pending_match(stage, home_team=team, away_team=TeamFactory(league=league))
    prediction = predict_autoplace(stage, n_referees_per_match=0)
    report = autoplace_stage(stage, n_referees_per_match=0)
    allowed = scheduling in ("try", "info")
    assert prediction.placed_count == report.placed_count == int(allowed)
    assert start_of(match) == (at(tournament, 9) if allowed else None)
    if scheduling == "try":
        assert any("Ordinary interview" in warning for p in report.placed for warning in p.warnings)
    elif scheduling == "info":
        assert not any(p.warnings for p in report.placed)


def _first_pass_prefers_a_free_slot_to_an_ordinary_try_event(setup, scope):
    tournament, league, stage, pitch, team = setup
    event(
        tournament,
        (9, 0),
        (9, 25),
        teams=[team] if scope == "team" else [],
        field=pitch if scope == "field" else None,
        scheduling="try",
    )
    match = pending_match(stage, home_team=team, away_team=TeamFactory(league=league))
    report = autoplace_stage(stage, n_referees_per_match=0)
    assert start_of(match) == at(tournament, 9, 25)
    assert not any(p.warnings for p in report.placed)


def test_ordinary_soft_event_autoplace(setup):
    """One world, each case a variant rolled back afterwards: building the world per test costs more than
    most cases spend checking."""
    run_variants(
        [
            *[
                (_ordinary_event_respects_its_scheduling_label_in_both_passes, case)
                for case in (
                    {"scope": "team", "scheduling": "try"},
                    {"scope": "team", "scheduling": ""},
                    {"scope": "team", "scheduling": "avoid"},
                    {"scope": "team", "scheduling": "info"},
                    {"scope": "field", "scheduling": "try"},
                )
            ],
            (_first_pass_prefers_a_free_slot_to_an_ordinary_try_event, {"scope": "team"}),
            (_first_pass_prefers_a_free_slot_to_an_ordinary_try_event, {"scope": "field"}),
        ],
        setup=setup,
    )
