"""Single-elim bracket planner and generator; shared guards live in test_fixtures_dispatcher."""

import pytest

from soccer.fixtures import FixtureGenerationError, generate_single_elim
from soccer.fixtures.single_elim import _bracket_plan
from soccer.models import STAGE_TYPE_SINGLE_ELIM
from soccer.tests.factories import make_soccer_stage


class TestBracketPlan:
    @pytest.mark.parametrize("bad_size", [0, 1, 3, 5, 6, 7, 9, 512, 1024])
    def test_rejects_unsupported_bracket_size(self, bad_size):
        with pytest.raises(ValueError, match="bracket_size must be one of"):
            _bracket_plan(t=2, bracket_size=bad_size, has_bronze=False)

    @pytest.mark.parametrize("bad_t", [0, 1, 5])
    def test_rejects_out_of_range_t(self, bad_t):
        with pytest.raises(ValueError, match=r"2 <= t <= bracket_size"):
            _bracket_plan(t=bad_t, bracket_size=4, has_bronze=False)


@pytest.mark.django_db
class TestGenerateSingleElim:
    def _stage(self, *, size, teams, bronze=True):
        stage, entries = make_soccer_stage(
            STAGE_TYPE_SINGLE_ELIM, entries=teams, se_bracket_size=size
        )
        stage.league.tournament.has_third_place_match = bronze
        stage.league.tournament.save(update_fields=["has_third_place_match"])
        return stage, [entry.team for entry in entries]

    @pytest.mark.parametrize(
        ("teams", "message"),
        [(0, "no active StageEntry"), (1, "at least 2 teams"), (5, r"5 teams.*bracket.*4")],
    )
    def test_refuses_bad_team_counts(self, teams, message):
        stage, _ = self._stage(size=4, teams=teams)
        with pytest.raises(FixtureGenerationError, match=message):
            generate_single_elim(stage)
