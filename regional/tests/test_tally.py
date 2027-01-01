"""Counting, and when replaced keys leave a count open to doubt."""

import pytest

from regional.ballot import tally


@pytest.mark.parametrize(
    ("reissues", "positions", "contestable"),
    [
        ([(1, 4)], [], 0),
        ([(1, 4)], [4, 4, 5], 0),  # every ballot was made after the old key stopped counting
        ([(1, 4)], [3], 1),
        ([(2, 4)], [1], 0),  # made before the old key was on the roll
        ([(1, 4), (2, 6)], [5], 1),
        ([(1, 4), (2, 6)], [3, 5], 2),
    ],
)
def test_a_reissue_is_contestable_when_a_ballot_was_cast_while_the_old_key_counted(
    reissues, positions, contestable
):
    assert tally.contestable_reissues(reissues, positions) == contestable


@pytest.mark.parametrize(
    ("counts", "contestable", "decided", "valid", "winner"),
    [
        ({1: 3, 2: 1}, 0, True, True, 1),
        ({1: 3, 2: 1}, 1, True, True, 1),
        ({1: 3, 2: 1}, 2, True, False, 1),  # the lead is no larger than the doubt
        ({1: 2, 2: 2, 3: 1}, 0, False, False, None),
        ({1: 0, 2: 0}, 0, False, False, None),
        ({1: 1}, 0, True, True, 1),
        ({}, 0, False, False, None),
    ],
)
def test_most_ballots_win_unless_tied_or_within_reach_of_the_replaced_keys(
    counts, contestable, decided, valid, winner
):
    result = tally.plurality(counts, contestable)

    assert (result["decided"], result["valid"], result["winner"]) == (decided, valid, winner)
    assert bool(result["reason"]) is not valid


@pytest.mark.parametrize(
    ("yes", "no", "majority", "passed"),
    [
        (2, 1, tally.SIMPLE, True),
        (2, 2, tally.SIMPLE, False),
        (2, 1, tally.TWO_THIRDS, True),
        (3, 2, tally.TWO_THIRDS, False),
        (1, 0, tally.TWO_THIRDS, True),
    ],
)
def test_a_motion_needs_its_majority_of_yes_and_no(yes, no, majority, passed):
    result = tally.motion(yes, no, 0, majority)

    assert (result["decided"], result["valid"], result["passed"]) == (True, True, passed)


@pytest.mark.parametrize(
    ("counts", "casting", "winner"),
    [
        ({1: 2, 2: 2}, 2, 2),
        ({1: 2, 2: 2}, None, None),
        ({1: 2, 2: 2, 3: 1}, 3, None),  # the chair voted for none of the tied
        ({1: 3, 2: 1}, 2, 1),  # no tie, nothing to decide
    ],
)
def test_a_casting_vote_decides_a_tie_for_first_place_and_nothing_else(counts, casting, winner):
    assert tally.plurality(counts, 0, casting)["winner"] == winner


@pytest.mark.parametrize(
    ("yes", "no", "majority", "passed"),
    [
        (2, 2, tally.SIMPLE, True),
        (1, 2, tally.SIMPLE, False),
        (2, 2, tally.TWO_THIRDS, False),  # a tie is not what two thirds fall short by
    ],
)
def test_a_casting_vote_for_a_tied_motion_passes_it_by_simple_majority(yes, no, majority, passed):
    assert tally.motion(yes, no, 0, majority, casting_yes=True)["passed"] is passed


def test_a_motion_with_abstentions_only_decides_nothing():
    result = tally.motion(0, 0, 0)

    assert (result["decided"], result["passed"]) == (False, False)


@pytest.mark.parametrize(
    ("yes", "no", "contestable", "majority", "passed", "valid"),
    [
        (3, 1, 1, tally.SIMPLE, True, True),
        (3, 2, 1, tally.SIMPLE, True, False),  # one Yes fewer is a tie
        (2, 3, 1, tally.SIMPLE, False, True),  # one No fewer is a tie, which fails all the same
        (2, 3, 2, tally.SIMPLE, False, False),
        (1, 3, 1, tally.SIMPLE, False, True),
        (4, 2, 1, tally.TWO_THIRDS, True, False),
        (1, 1, 1, tally.TWO_THIRDS, False, False),  # without the No it would have passed
        (0, 1, 1, tally.SIMPLE, False, False),  # without the No nothing is left to count
    ],
)
def test_a_motion_stands_only_if_the_replaced_keys_could_not_have_turned_it(
    yes, no, contestable, majority, passed, valid
):
    result = tally.motion(yes, no, contestable, majority)

    assert (result["passed"], result["valid"]) == (passed, valid)
