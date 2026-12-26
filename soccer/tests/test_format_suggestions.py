"""Pure format suggestions: candidate set, match maths, fit flag and ranking."""

import pytest

from soccer.fixtures.round_robin import _berger_pairings_for_group
from soccer.stages.format_suggestions import (
    format_minutes,
    round_robin_matches,
    suggest_formats,
)


def _by_key(suggestions):
    return {s.key: s for s in suggestions}


# --- match maths agrees with the generators ------------------------------------


@pytest.mark.parametrize("n", range(1, 12))
def test_round_robin_count_matches_the_berger_generator(n):
    assert round_robin_matches(n) == len(_berger_pairings_for_group(list(range(n)), rr_legs=1))


@pytest.mark.parametrize(
    ("minutes", "label"), [(0, "0 min"), (45, "45 min"), (60, "1 h"), (95, "1 h 35 min")]
)
def test_format_minutes(minutes, label):
    assert format_minutes(minutes) == label


# --- candidate set -------------------------------------------------------------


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


# --- ranking -------------------------------------------------------------------
