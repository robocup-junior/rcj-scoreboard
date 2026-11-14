"""Inspection points (P-S11b, data part): derived from the profile's mode until stored, the
checklist a league works through, and the 0062 data step."""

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


@pytest.mark.django_db
class TestPointsFor:
    def test_a_league_without_points_has_none(self, league):
        assert points_for(league) == []

    def test_a_profile_alone_makes_no_point(self, league):
        LeagueInspectionFactory(league=league, mode=None)
        assert points_for(league) == []
        assert LeagueInspection.objects.get(league=league).mode is None

    def test_stored_active_points_keep_their_order(self, league):
        late = InspectionPointFactory(league=league, name="Late", order=2)
        early = InspectionPointFactory(league=league, name="Early", order=1)
        InspectionPointFactory(league=league, name="Off", order=0, active=False)
        assert points_for(league) == [early, late]

    def test_other_leagues_points_are_not_mixed_in(self, league):
        mine = InspectionPointFactory(league=league)
        InspectionPointFactory(league=LeagueFactory(tournament=league.tournament, abbrev="X"))
        assert points_for(league) == [mine]

    @pytest.mark.parametrize(
        "moments, mode",
        [
            (("once",), "once"),
            (("daily",), "daily"),
            (("before_each",), "every_game"),
            (("once", "daily"), "daily"),
            (("once", "before_each"), "every_game"),
            ((), None),
        ],
    )
    def test_the_profile_mode_is_the_strictest_active_moment(self, league, moments, mode):
        profile = LeagueInspectionFactory(league=league, mode=None)
        for i, moment in enumerate(moments):
            InspectionPointFactory(league=league, name=f"P{i}", moment=moment)
        InspectionPointFactory(league=league, name="Off", moment="before_each", active=False)
        assert profile.mode == mode


@pytest.mark.django_db
class TestPointForRecording:
    def test_a_match_uses_the_per_match_point_else_the_others(self, league):
        check_in = InspectionPointFactory(league=league, name="In", moment="once", order=0)
        per_match = InspectionPointFactory(
            league=league, name="Match", moment="before_each", order=1
        )
        assert point_for_recording(league, occasion="match:1") == per_match
        assert point_for_recording(league) == check_in

    def test_only_a_per_match_point_serves_a_plain_inspection_too(self, league):
        per_match = InspectionPointFactory(league=league, name="M", moment="before_each")
        assert point_for_recording(league) == per_match

    def test_none_without_a_point(self, league):
        assert point_for_recording(league) is None


@pytest.mark.django_db
class TestChecklistFor:
    def test_none_without_a_point(self, league):
        assert checklist_for(league) is None

    def test_the_recording_points_checklist(self, league):
        chosen = seed_checklist(league.tournament, "vision", "Chosen")
        InspectionPointFactory(league=league, checklist=chosen)
        assert checklist_for(league) == chosen

    def test_a_point_without_a_checklist_has_none(self, league):
        InspectionPointFactory(league=league, checklist=None)
        seed_checklist(league.tournament, "infrared")
        assert checklist_for(league) is None

    def test_the_per_match_points_checklist_serves_a_match(self, league):
        a = seed_checklist(league.tournament, "vision", "A")
        b = seed_checklist(league.tournament, "infrared", "B")
        InspectionPointFactory(league=league, name="In", moment="once", checklist=a)
        InspectionPointFactory(league=league, name="M", moment="before_each", checklist=b)
        assert checklist_for(league) == a
        assert checklist_for(league, occasion="match:1") == b
