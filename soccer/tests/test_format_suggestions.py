"""Pure format suggestions: candidate set, match maths, fit flag and ranking."""

import pytest

from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
    max_rounds_for,
)
from soccer.stages.format_suggestions import (
    group_sizes_for,
    suggest_formats,
    swiss_rounds_for,
)


def _by_key(suggestions):
    return {s.key: s for s in suggestions}


# --- match maths agrees with the generators ------------------------------------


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


# --- candidate set -------------------------------------------------------------


@pytest.mark.sweep
def test_groups_plus_knockout_for_an_odd_field():
    suggestion = _by_key(suggest_formats(11, 1, 600, 30))["groups3-se4"]
    # The smallest group guarantees its size minus one.
    assert (suggestion.matches_per_team, suggestion.match_count) == (2, 19)
    groups, finals = suggestion.stages
    assert groups.stage_type == STAGE_TYPE_ROUND_ROBIN
    assert (groups.name, groups.rr_legs, groups.group_sizes) == ("Groups", 1, (4, 4, 3))
    # 6 + 6 + 3: the 3-team group's phantom seat never becomes a match.
    assert groups.match_count == 15
    assert groups.num_qualifiers == 4
    assert finals.stage_type == STAGE_TYPE_SINGLE_ELIM
    assert (finals.name, finals.se_bracket_size, finals.match_count) == ("Finals (top 4)", 4, 4)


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


# --- pitch time and fit --------------------------------------------------------


@pytest.mark.sweep
def test_fits_compares_against_every_field():
    # rr1 for 6 teams needs 15 * 30 = 450 pitch-minutes.
    assert _by_key(suggest_formats(6, 2, 225, 30))["rr1"].fits is True
    assert _by_key(suggest_formats(6, 2, 224, 30))["rr1"].fits is False
    assert _by_key(suggest_formats(6, 1, 450, 30))["rr1"].fits is True
    # Without fields or a time the fit is unknown.
    for fields, minutes in [(0, 600), (2, None), (2, 0)]:
        assert {s.fits for s in suggest_formats(6, fields, minutes, 30)} == {None}
