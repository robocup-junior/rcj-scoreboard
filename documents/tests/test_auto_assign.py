"""Auto-assignment of document reviewers: the pure algorithm (``documents.auto_assign.plan``)."""

import itertools
import random
from collections import Counter

import pytest

from documents.auto_assign import Candidate, plan

pytestmark = pytest.mark.sweep


def _pool(*caps):
    return [Candidate(key=i, name=f"R{i}", cap=c) for i, c in enumerate(caps)]


def _everyone(teams, candidates):
    return {team: {c.key for c in candidates} for team in teams}


def _load(result):
    return Counter(key for _team, key in result.assignments)


def test_every_team_gets_three_distinct_reviewers():
    teams = list(range(6))
    pool = _pool(10, 10, 10, 10)

    result = plan(teams, pool, _everyone(teams, pool), {})

    per_team = Counter(team for team, _key in result.assignments)
    assert per_team == {team: 3 for team in teams}
    assert len(set(result.assignments)) == len(result.assignments)  # one slot per reviewer and team


def test_reviews_are_shared_evenly_whatever_the_numbers():
    teams = list(range(10))
    pool = _pool(50, 10, 20, 30)  # 30 slots

    result = plan(teams, pool, _everyone(teams, pool), {})

    assert sorted(_load(result).values()) == [7, 7, 8, 8]


def test_nobody_gets_more_than_their_number():
    teams = list(range(12))
    pool = _pool(50, 2, 50, 50)  # 36 slots

    result = plan(teams, pool, _everyone(teams, pool), {})

    load = _load(result)
    assert load[1] == 2
    assert sum(load.values()) == 36 and result.short == {}


def test_teams_stay_short_when_the_numbers_run_out():
    teams = list(range(4))
    pool = _pool(4, 4, 2)  # 12 slots, room for 10

    result = plan(teams, pool, _everyone(teams, pool), {})

    load = _load(result)
    assert load == {0: 4, 1: 4, 2: 2}
    assert sum(result.short.values()) == 2


def test_existing_assignments_count_toward_the_number():
    teams = [0, 1, 2]
    pool = _pool(2, 9, 9, 9)
    existing = {0: {0}, 1: {0}}  # R0 reviews two teams already: their number

    result = plan(teams, pool, _everyone(teams, pool), existing)

    assert (2, 0) not in result.assignments
    assert result.short == {}


def test_equal_loads_go_to_the_first_name():
    teams = [0, 1]
    pool = _pool(9, 9, 3, 9)  # 6 slots over 4 reviewers

    result = plan(teams, pool, _everyone(teams, pool), {})

    load = _load(result)
    assert sorted(load.values()) == [1, 1, 2, 2]
    assert load[0] == 2 and load[1] == 2  # ties: the first name
    assert load[2] == 1


def test_existing_assignments_count_toward_three_and_are_not_duplicated():
    teams = [0, 1]
    pool = _pool(9, 9, 9, 9)
    existing = {0: {0, 1, 2}, 1: {0}}

    result = plan(teams, pool, _everyone(teams, pool), existing)

    assert not any(team == 0 for team, _key in result.assignments)
    assert Counter(team for team, _key in result.assignments) == {1: 2}
    assert (1, 0) not in result.assignments
    assert result.short == {}


def test_rerunning_after_applying_proposes_nothing():
    teams = list(range(5))
    pool = _pool(4, 2, 3, 5)
    first = plan(teams, pool, _everyone(teams, pool), {})
    existing: dict[int, set] = {}
    for team, key in first.assignments:
        existing.setdefault(team, set()).add(key)

    again = plan(teams, pool, _everyone(teams, pool), existing)

    assert again.assignments == [] and again.short == first.short


def test_reviewers_outside_the_pool_count_as_existing_reviews():
    teams = [0]
    pool = _pool(3, 3)
    existing = {0: {"someone added by hand", "another"}}

    result = plan(teams, pool, _everyone(teams, pool), existing)

    assert result.assignments == [(0, 0)]
    assert result.short == {}


def test_an_existing_assignment_lowers_a_reviewers_new_share():
    teams = [0, 1, 2, 3]
    pool = _pool(9, 9)  # two reviewers; each team needs 3 so one of them is always short
    existing = {0: {0}, 1: {0}, 2: {0}, 3: {0}}

    result = plan(teams, pool, _everyone(teams, pool), existing)

    # R0 already reviews every team; only R1 is added, and each team still lacks one.
    assert sorted(result.assignments) == [(0, 1), (1, 1), (2, 1), (3, 1)]
    assert result.short == {0: 1, 1: 1, 2: 1, 3: 1}


def test_teams_with_too_few_eligible_reviewers_are_reported_short():
    teams = [0, 1]
    pool = _pool(9, 9, 9)
    eligible = {0: {0, 1, 2}, 1: {0, 1}}  # team 1: the third reviewer has a conflict

    result = plan(teams, pool, eligible, {})

    assert result.short == {1: 1}
    assert Counter(team for team, _key in result.assignments) == {0: 3, 1: 2}


def test_no_eligible_reviewers_leaves_every_slot_open():
    teams = [0, 1]

    result = plan(teams, [], {0: set(), 1: set()}, {})

    assert result.assignments == [] and result.short == {0: 3, 1: 3}


def test_target_is_configurable():
    teams = [0]
    pool = _pool(3, 3, 3)

    result = plan(teams, pool, _everyone(teams, pool), {}, target=2)

    assert len(result.assignments) == 2


def test_small_numbers_do_not_strand_room_left_on_the_big_ones():
    """A greedy pick spends C, D and E first and leaves the last team short; there is a full
    assignment: every team gets A and B and one of C, D and E."""
    teams = [0, 1, 2]
    pool = _pool(3, 3, 1, 1, 1)

    result = plan(teams, pool, _everyone(teams, pool), {})

    assert result.short == {}
    load = _load(result)
    assert load == {0: 3, 1: 3, 2: 1, 3: 1, 4: 1}


def _best(teams, pool, eligible, existing, target=3):
    """By brute force: the most slots that can be filled, and the least sum of squared loads
    among the assignments that fill that many."""
    by_key = {c.key: c for c in pool}
    have = {t: set(existing.get(t, ())) for t in teams}
    choices = []
    for t in teams:
        need = max(0, target - len(have[t]))
        options = [k for k in eligible[t] if k in by_key and k not in have[t]]
        choices.append(
            [s for n in range(need + 1) for s in itertools.combinations(sorted(options), n)]
        )
    best = None
    base = Counter({k: sum(k in have[t] for t in teams) for k in by_key})
    for pick in itertools.product(*choices):
        load = base.copy()
        for chosen in pick:
            load.update(chosen)
        if any(
            load[k] > max(by_key[k].cap, base[k]) or (load[k] > base[k] > by_key[k].cap)
            for k in by_key
        ):
            continue
        score = (-sum(len(c) for c in pick), sum(v * v for v in load.values()))
        best = score if best is None or score < best else best
    return -best[0], best[1]


@pytest.mark.parametrize("seed", range(150))
def test_the_plan_fills_the_most_slots_as_evenly_as_possible(seed):
    rng = random.Random(seed)
    teams = list(range(rng.randint(1, 3)))
    pool = _pool(*(rng.randint(0, 3) for _ in range(rng.randint(1, 4))))
    keys = [c.key for c in pool]
    eligible = {t: {k for k in keys if rng.random() < 0.8} for t in teams}
    existing = {t: {k for k in keys if rng.random() < 0.15} for t in teams}

    result = plan(teams, pool, eligible, existing)

    assert len(set(result.assignments)) == len(result.assignments)
    assert all(k in eligible[t] and k not in existing[t] for t, k in result.assignments)
    load = Counter({c.key: sum(c.key in existing[t] for t in teams) for c in pool})
    load.update(k for _t, k in result.assignments)
    new = _load(result)
    assert all(not new[c.key] or load[c.key] <= c.cap for c in pool)
    filled, squares = _best(teams, pool, eligible, existing)
    assert len(result.assignments) == filled
    assert sum(v * v for v in load.values()) == squares
    assert plan(teams, pool, eligible, existing) == result  # deterministic
