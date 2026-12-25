"""Pure format suggestions: candidate set, match maths, fit flag and ranking."""

from fractions import Fraction

import pytest

from soccer.fixtures.round_robin import _berger_pairings_for_group
from soccer.fixtures.single_elim import plan_knockout
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
    max_rounds_for,
)
from soccer.stages.format_suggestions import (
    format_minutes,
    group_sizes_for,
    knockout_size_for,
    round_robin_matches,
    single_elim_matches,
    suggest_formats,
    swiss_matches,
    swiss_rounds_for,
)


def _by_key(suggestions):
    return {s.key: s for s in suggestions}


# --- match maths agrees with the generators ------------------------------------


@pytest.mark.parametrize("n", range(1, 12))
def test_round_robin_count_matches_the_berger_generator(n):
    assert round_robin_matches(n) == len(_berger_pairings_for_group(list(range(n)), rr_legs=1))


@pytest.mark.sweep
@pytest.mark.parametrize("size", [2, 4, 8, 16])
@pytest.mark.parametrize("bronze", [True, False])
def test_single_elim_count_matches_a_full_bracket_plan(size, bronze):
    plan = plan_knockout("bracket", t=size, bracket_size=size, has_bronze=bronze)
    assert single_elim_matches(size, third_place_match=bronze) == len(plan)


@pytest.mark.sweep
def test_single_elim_bronze_needs_two_semi_finals():
    assert single_elim_matches(2, third_place_match=True) == 1
    assert single_elim_matches(4, third_place_match=True) == 4
    assert single_elim_matches(4, third_place_match=False) == 3
    assert single_elim_matches(8, third_place_match=True) == 8


@pytest.mark.sweep
@pytest.mark.parametrize(("n", "rounds", "matches"), [(8, 4, 16), (7, 4, 12), (5, 4, 8)])
def test_swiss_count_leaves_byes_off_the_pitch(n, rounds, matches):
    assert swiss_matches(n, rounds) == matches


@pytest.mark.sweep
@pytest.mark.parametrize(
    ("n", "rounds"), [(4, 3), (5, 4), (8, 4), (9, 5), (16, 5), (17, 6), (32, 6), (33, 7)]
)
def test_swiss_rounds_is_ceil_log2_plus_one(n, rounds):
    assert swiss_rounds_for(n) == rounds


@pytest.mark.sweep
def test_swiss_rounds_are_capped_to_avoid_forced_rematches_and_5_without_teams():
    assert [swiss_rounds_for(n) for n in (2, 3, 4)] == [max_rounds_for(n) for n in (2, 3, 4)]
    assert swiss_rounds_for(None) == swiss_rounds_for(1) == 5


@pytest.mark.sweep
@pytest.mark.parametrize(
    ("n", "sizes"),
    [
        (6, (3, 3)),
        (7, (4, 3)),
        (10, (5, 5)),
        (11, (4, 4, 3)),
        (12, (4, 4, 4)),
        (13, (5, 4, 4)),
        (20, (5, 5, 5, 5)),
        (21, (5, 4, 4, 4, 4)),
    ],
)
def test_group_sizes_are_fewest_groups_of_at_most_five(n, sizes):
    assert group_sizes_for(n) == sizes
    assert sum(sizes) == n


@pytest.mark.sweep
@pytest.mark.parametrize(("n", "size"), [(4, 4), (15, 4), (16, 8), (40, 8)])
def test_knockout_size(n, size):
    assert knockout_size_for(n) == size


@pytest.mark.parametrize(
    ("minutes", "label"), [(0, "0 min"), (45, "45 min"), (60, "1 h"), (95, "1 h 35 min")]
)
def test_format_minutes(minutes, label):
    assert format_minutes(minutes) == label


# --- candidate set -------------------------------------------------------------


@pytest.mark.sweep
@pytest.mark.parametrize("n", [0, 1])
def test_no_suggestions_below_two_teams(n):
    assert suggest_formats(n, 2, 600, 30) == []


@pytest.mark.sweep
@pytest.mark.parametrize("n", [2, 3])
def test_two_or_three_teams_only_get_a_round_robin(n):
    [only] = suggest_formats(n, 1, 600, 30)
    assert only.key == "rr1"
    assert only.match_count == round_robin_matches(n)
    assert only.matches_per_team == n - 1


@pytest.mark.sweep
def test_swiss_joins_at_four_teams_and_groups_at_six():
    assert set(_by_key(suggest_formats(4, 1, 600, 30))) == {"rr1", "swiss3-se4"}
    assert set(_by_key(suggest_formats(5, 1, 600, 30))) == {"rr1", "swiss4-se4"}
    assert set(_by_key(suggest_formats(6, 1, 600, 30))) == {"rr1", "swiss4-se4", "groups2-se4"}


@pytest.mark.sweep
def test_round_robin_stage_shape():
    [stage] = _by_key(suggest_formats(6, 1, 600, 30))["rr1"].stages
    assert (stage.name, stage.stage_type, stage.rr_legs) == ("Round robin", "round_robin", 1)
    assert (stage.swiss_rounds, stage.se_bracket_size, stage.num_qualifiers) == (None, None, None)
    assert stage.match_count == 15


@pytest.mark.sweep
def test_groups_plus_knockout_for_an_odd_field():
    groups, finals = _by_key(suggest_formats(11, 1, 600, 30))["groups3-se4"].stages
    assert groups.stage_type == STAGE_TYPE_ROUND_ROBIN
    assert (groups.name, groups.rr_legs, groups.group_sizes) == ("Groups", 1, (4, 4, 3))
    # 6 + 6 + 3: the 3-team group's phantom seat never becomes a match.
    assert groups.match_count == 15
    assert groups.num_qualifiers == 4
    assert finals.stage_type == STAGE_TYPE_SINGLE_ELIM
    assert (finals.name, finals.se_bracket_size, finals.match_count) == ("Finals (top 4)", 4, 4)


@pytest.mark.sweep
def test_groups_guarantee_the_smallest_group_size_minus_one():
    suggestion = _by_key(suggest_formats(11, 1, 600, 30))["groups3-se4"]
    assert suggestion.matches_per_team == 2
    assert suggestion.match_count == 19


@pytest.mark.sweep
def test_top_eight_knockout_from_sixteen_teams():
    by_key = _by_key(suggest_formats(20, 1, 600, 30))
    assert set(by_key) == {"rr1", "groups4-se8", "swiss6-se8"}
    groups, finals = by_key["groups4-se8"].stages
    assert groups.num_qualifiers == 8
    assert (finals.name, finals.se_bracket_size, finals.match_count) == ("Finals (top 8)", 8, 8)
    assert by_key["groups4-se8"].match_count == 4 * 10 + 8


@pytest.mark.sweep
@pytest.mark.parametrize(("n", "per_team"), [(8, 4), (9, 4)])
def test_swiss_plus_knockout(n, per_team):
    suggestion = _by_key(suggest_formats(n, 1, 600, 30))[f"swiss{swiss_rounds_for(n)}-se4"]
    swiss, finals = suggestion.stages
    assert swiss.stage_type == STAGE_TYPE_SWISS
    assert (swiss.name, swiss.swiss_rounds, swiss.num_qualifiers) == ("Swiss", 4 + n % 2, 4)
    assert swiss.match_count == swiss.swiss_rounds * (n // 2)
    # Odd field: one team per round sits out on a bye, so the guarantee drops by one.
    assert suggestion.matches_per_team == per_team
    assert finals.se_bracket_size == 4


@pytest.mark.sweep
def test_third_place_match_is_optional():
    with_bronze = _by_key(suggest_formats(8, 1, 600, 30))["groups2-se4"]
    without = _by_key(suggest_formats(8, 1, 600, 30, third_place_match=False))["groups2-se4"]
    assert with_bronze.match_count - without.match_count == 1
    assert without.stages[1].match_count == 3


@pytest.mark.sweep
def test_keys_are_unique():
    for n in range(2, 41):
        keys = [s.key for s in suggest_formats(n, 2, 600, 30)]
        assert len(keys) == len(set(keys)), n


@pytest.mark.sweep
def test_keys_do_not_depend_on_field_time():
    keys = {s.key for s in suggest_formats(20, 2, 600, 30)}
    assert keys == {s.key for s in suggest_formats(20, 0, None, 45)}


def test_stage_summaries():
    by_key = _by_key(suggest_formats(11, 1, 600, 30))
    assert [s.summary for s in by_key["rr1"].stages] == ["everyone plays everyone"]
    assert [s.summary for s in by_key["groups3-se4"].stages] == [
        "3 groups of 3-4",
        "knockout + 3rd place",
    ]
    no_bronze = _by_key(suggest_formats(11, 1, 600, 30, third_place_match=False))
    assert no_bronze["groups3-se4"].stages[1].summary == "knockout"
    assert by_key["swiss5-se4"].stages[0].summary == "5 rounds"
    assert _by_key(suggest_formats(8, 1, 600, 30))["groups2-se4"].stages[0].summary == (
        "2 groups of 4"
    )


# --- pitch time and fit --------------------------------------------------------


def test_pitch_minutes_is_matches_times_slot():
    suggestion = _by_key(suggest_formats(6, 2, 600, 30))["rr1"]
    assert suggestion.pitch_minutes == 15 * 30
    assert suggestion.pitch_time == "7 h 30 min"


@pytest.mark.sweep
def test_fits_compares_against_every_field():
    # rr1 for 6 teams needs 15 * 30 = 450 pitch-minutes.
    assert _by_key(suggest_formats(6, 2, 225, 30))["rr1"].fits is True
    assert _by_key(suggest_formats(6, 2, 224, 30))["rr1"].fits is False
    assert _by_key(suggest_formats(6, 1, 450, 30))["rr1"].fits is True


@pytest.mark.sweep
def test_fits_is_exact_with_a_fractional_per_field_average():
    assert _by_key(suggest_formats(6, 3, Fraction(450, 3), 30))["rr1"].fits is True


@pytest.mark.sweep
@pytest.mark.parametrize(("fields", "minutes"), [(0, 600), (2, None), (2, 0), (0, None)])
def test_fit_is_unknown_without_fields_or_time(fields, minutes):
    suggestions = suggest_formats(8, fields, minutes, 30)
    assert suggestions
    assert {s.fits for s in suggestions} == {None}


# --- ranking -------------------------------------------------------------------


@pytest.mark.sweep
def test_everything_fits_ranks_by_matches_per_team():
    keys = [s.key for s in suggest_formats(8, 4, 10_000, 30)]
    assert keys == ["rr1", "swiss4-se4", "groups2-se4"]


@pytest.mark.sweep
def test_fitting_formats_rank_before_ones_that_do_not():
    # 20 teams, 2 pitches * 12 h: groups (48 * 30 = 1440) fits, rr1 (5700) and Swiss (2040) do not.
    suggestions = suggest_formats(20, 2, 720, 30)
    assert [(s.key, s.fits) for s in suggestions] == [
        ("groups4-se8", True),
        ("rr1", False),
        ("swiss6-se8", False),
    ]


@pytest.mark.sweep
def test_unknown_fit_ranks_by_matches_per_team():
    keys = [s.key for s in suggest_formats(20, 0, None, 30)]
    assert keys == ["rr1", "swiss6-se8", "groups4-se8"]


@pytest.mark.sweep
def test_equal_matches_per_team_prefers_fewer_matches():
    # 4 teams: both guarantee 3 matches; the round robin needs 6, Swiss + knockout 10.
    suggestions = suggest_formats(4, 1, 10_000, 30)
    assert [(s.key, s.matches_per_team, s.match_count) for s in suggestions] == [
        ("rr1", 3, 6),
        ("swiss3-se4", 3, 10),
    ]
