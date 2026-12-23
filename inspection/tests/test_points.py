"""Inspection points: a league's stored points in order, the point a recording uses and the
checklist a league works through."""

import pytest

from core.tests.factories import LeagueFactory
from inspection.checklists import (
    checklist_for,
    point_for_recording,
    points_for,
    seed_checklist,
)
from inspection.models import LeagueInspection
from inspection.tests.factories import InspectionPointFactory, LeagueInspectionFactory

pytestmark = pytest.mark.sweep


def _league(league, abbrev):
    return LeagueFactory(tournament=league.tournament, abbrev=abbrev)


@pytest.mark.django_db
def test_a_leagues_points_the_recording_point_and_its_checklist(league):
    """Slow on purpose: the cases need a league each, built once in one tournament."""
    # A league without points has none; a profile alone makes none.
    empty = _league(league, "E1")
    assert points_for(empty) == []
    assert point_for_recording(empty) is None
    assert checklist_for(empty) is None
    LeagueInspectionFactory(league=empty, mode=None)
    assert points_for(empty) == []
    assert LeagueInspection.objects.get(league=empty).mode is None

    # Stored active points keep their order; other leagues' points are not mixed in.
    late = InspectionPointFactory(league=league, name="Late", order=2)
    early = InspectionPointFactory(league=league, name="Early", order=1)
    InspectionPointFactory(league=league, name="Off", order=0, active=False)
    InspectionPointFactory(league=_league(league, "X"))
    assert points_for(league) == [early, late]

    # The profile mode is the strictest active moment.
    for i, (moments, mode) in enumerate(
        [
            (("once",), "once"),
            (("once", "daily"), "daily"),
            (("once", "before_each"), "every_game"),
            ((), None),
        ]
    ):
        other = _league(league, f"M{i}")
        profile = LeagueInspectionFactory(league=other, mode=None)
        for j, moment in enumerate(moments):
            InspectionPointFactory(league=other, name=f"P{j}", moment=moment)
        InspectionPointFactory(league=other, name="Off", moment="before_each", active=False)
        assert profile.mode == mode, moments

    # A match uses the per-match point, else the others; a per-match point alone serves a plain
    # inspection too; the checklist follows the point.
    plain = _league(league, "R1")
    a = seed_checklist(league.tournament, "vision", "A")
    b = seed_checklist(league.tournament, "infrared", "B")
    check_in = InspectionPointFactory(league=plain, name="In", moment="once", order=0, checklist=a)
    per_match = InspectionPointFactory(
        league=plain, name="Match", moment="before_each", order=1, checklist=b
    )
    assert point_for_recording(plain, occasion="match:1") == per_match
    assert point_for_recording(plain) == check_in
    assert checklist_for(plain) == a
    assert checklist_for(plain, occasion="match:1") == b
    only = _league(league, "R2")
    solo = InspectionPointFactory(league=only, name="M", moment="before_each")
    assert point_for_recording(only) == solo
