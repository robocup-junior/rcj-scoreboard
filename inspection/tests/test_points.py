"""Inspection points: a league's stored points in order, the point a recording uses."""

import pytest

from core.tests.factories import LeagueFactory
from inspection.models import LeagueInspection
from inspection.points import point_for_recording, points_for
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
    LeagueInspectionFactory(league=empty, mode=None)
    assert points_for(empty) == []
    setup = LeagueInspection.objects.get(league=empty)
    assert setup.mode is None and setup.on_missing == LeagueInspection.OnMissing.BLOCK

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

    # An inspection for no match uses the point that is not per match; a per-match point alone
    # serves it too.
    plain = _league(league, "R1")
    InspectionPointFactory(league=plain, name="Match", moment="before_each", order=0)
    check_in = InspectionPointFactory(league=plain, name="In", moment="once", order=1)
    assert point_for_recording(plain) == check_in
    only = _league(league, "R2")
    solo = InspectionPointFactory(league=only, name="M", moment="before_each")
    assert point_for_recording(only) == solo
