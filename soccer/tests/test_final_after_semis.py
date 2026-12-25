"""A Final stage after a semi-final stage (P-S2, A 19): with the third-place tick it takes the 2
winners and the 2 losers (a final and a small final), without it the 2 winners."""

import pytest

from core.models import StageEntry
from core.tests.factories import StageFactory
from soccer.fixtures.generate import generate_fixtures
from soccer.models import (
    KNOCKOUT_BRACKET,
    KNOCKOUT_FINAL_THIRD,
    STAGE_TYPE_SINGLE_ELIM,
    SoccerStageConfig,
    knockout_choice_for,
    knockout_choices,
    parse_knockout_choice,
    plays_third_place,
)
from soccer.services.auto_seed import auto_seed_from_source
from soccer.tests.factories import SoccerStageConfigFactory
from soccer.tests.ranking_helpers import knockout
from tests.facets import run_facets

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]


def _final_stage(source, *, third):
    values = parse_knockout_choice("2", third_place_match=third)
    stage = StageFactory(
        league=source.stage.league, stage_type=STAGE_TYPE_SINGLE_ELIM, order=source.stage.order + 1
    )
    SoccerStageConfigFactory(
        stage=stage,
        **values,
        seed_source_stage=source.stage,
        takes_from_place=1,
        takes_to_place=values["se_bracket_size"],
    )
    return stage


def facet_the_choices_have_no_final_and_third_place_entry_and_the_tick_makes_a_small_final():
    values = [value for value, _ in knockout_choices()]
    assert KNOCKOUT_FINAL_THIRD not in values
    assert values[:5] == ["2", "round:4", "round:8", "round:16", "page_playoff"]
    for tick, fmt, size in ((True, KNOCKOUT_FINAL_THIRD, 4), (False, KNOCKOUT_BRACKET, 2)):
        assert parse_knockout_choice("2", third_place_match=tick) == {
            "knockout_format": fmt,
            "se_bracket_size": size,
            "third_place_match": tick,
        }
    # A stored final and third place reads back as the Final with the tick on.
    config = SoccerStageConfig(knockout_format=KNOCKOUT_FINAL_THIRD, se_bracket_size=4)
    assert knockout_choice_for(config) == "2" and plays_third_place(config)
    plain = SoccerStageConfig(knockout_format=KNOCKOUT_BRACKET, se_bracket_size=2)
    assert not plays_third_place(plain)  # a bracket of 2 has no third place, whatever the flag


def facet_a_four_team_final_takes_the_winners_and_the_losers_of_the_semi_finals():
    semis = knockout(4)
    semis.play(upsets={"SF2"})  # 3 beats 2: finalists 1 and 3, semi losers 2 and 4
    final = _final_stage(semis, third=True)
    result = auto_seed_from_source(final)
    seeded = [semis.seed[e.team_id] for e in sorted(result, key=lambda e: e.seed)]
    assert seeded == [1, 3, 2, 4]  # the winners first, then the losers
    matches = {m.code.rsplit(":", 1)[1]: m for m in generate_fixtures(final)}
    assert set(matches) == {"F", "3RD"}
    assert (matches["F"].home_team, matches["F"].away_team) == (semis.team[1], semis.team[3])
    assert (matches["3RD"].home_team, matches["3RD"].away_team) == (semis.team[2], semis.team[4])


def facet_a_two_team_final_takes_only_the_winners():
    semis = knockout(4)
    semis.play()
    final = _final_stage(semis, third=False)
    auto_seed_from_source(final)
    assert StageEntry.objects.filter(stage=final).count() == 2
    matches = generate_fixtures(final)
    assert [m.code.rsplit(":", 1)[1] for m in matches] == ["F"]


def test_a_final_after_semis():
    """A Final stage after a semi-final stage: one bracket per facet, each rolled back (run_facets)."""
    run_facets(
        locals(),
        facet_the_choices_have_no_final_and_third_place_entry_and_the_tick_makes_a_small_final,
        facet_a_four_team_final_takes_the_winners_and_the_losers_of_the_semi_finals,
        facet_a_two_team_final_takes_only_the_winners,
    )
