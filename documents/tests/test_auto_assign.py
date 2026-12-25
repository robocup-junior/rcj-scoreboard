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


def test_reviews_are_shared_evenly_whatever_the_numbers():
    teams = list(range(10))
    pool = _pool(50, 10, 20, 30)  # 30 slots

    result = plan(teams, pool, _everyone(teams, pool), {})

    assert sorted(_load(result).values()) == [7, 7, 8, 8]


def test_equal_loads_go_to_the_first_name():
    teams = [0, 1]
    pool = _pool(9, 9, 3, 9)  # 6 slots over 4 reviewers

    result = plan(teams, pool, _everyone(teams, pool), {})

    load = _load(result)
    assert sorted(load.values()) == [1, 1, 2, 2]
    assert load[0] == 2 and load[1] == 2  # ties: the first name
    assert load[2] == 1


def test_reviewers_outside_the_pool_count_as_existing_reviews():
    teams = [0]
    pool = _pool(3, 3)
    existing = {0: {"someone added by hand", "another"}}

    result = plan(teams, pool, _everyone(teams, pool), existing)

    assert result.assignments == [(0, 0)]
    assert result.short == {}


def test_teams_with_too_few_eligible_reviewers_are_reported_short():
    teams = [0, 1]
    pool = _pool(9, 9, 9)
    eligible = {0: {0, 1, 2}, 1: {0, 1}}  # team 1: the third reviewer has a conflict

    result = plan(teams, pool, eligible, {})

    assert result.short == {1: 1}
    assert Counter(team for team, _key in result.assignments) == {0: 3, 1: 2}


def test_target_is_configurable():
    teams = [0]
    pool = _pool(3, 3, 3)

    result = plan(teams, pool, _everyone(teams, pool), {}, target=2)

    assert len(result.assignments) == 2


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
    have = {t: len(existing[t]) + sum(team == t for team, _k in result.assignments) for t in teams}
    assert all(have[t] <= max(3, len(existing[t])) for t in teams)
    assert result.short == {t: 3 - n for t, n in have.items() if n < 3}
    assert sum(v * v for v in load.values()) == squares
    assert plan(teams, pool, eligible, existing) == result  # deterministic
