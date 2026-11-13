"""Auto-assignment of document reviewers: the pure algorithm (``documents.auto_assign.plan``)."""

from collections import Counter

from documents.auto_assign import Candidate, plan


def _pool(*times):
    return [Candidate(key=i, name=f"R{i}", time=t) for i, t in enumerate(times)]


def _everyone(teams, candidates):
    return {team: {c.key for c in candidates} for team in teams}


def _load(result):
    return Counter(key for _team, key in result.assignments)


def test_every_team_gets_three_distinct_reviewers():
    teams = list(range(6))
    pool = _pool(3, 3, 3, 3)

    result = plan(teams, pool, _everyone(teams, pool), {})

    per_team = Counter(team for team, _key in result.assignments)
    assert per_team == {team: 3 for team in teams}
    assert len(set(result.assignments)) == len(result.assignments)  # one slot per reviewer and team


def test_load_follows_review_time():
    teams = list(range(12))
    pool = _pool(5, 1, 2, 2)

    result = plan(teams, pool, _everyone(teams, pool), {})

    # 36 slots; nobody can review a team twice, so the big share is capped at 12 teams.
    load = _load(result)
    assert load[0] == 12
    assert load[1] < load[2] and load[1] < load[3]
    assert sum(load.values()) == 36


def test_proportional_shares_when_no_one_is_capped():
    teams = list(range(10))
    pool = _pool(4, 2, 2, 2)  # 30 slots, shares 12.5 / 6.25 ... capped at 10 for the first

    result = plan(teams, pool, _everyone(teams, pool), {})

    load = _load(result)
    assert load[0] == 10
    assert sorted(load[k] for k in (1, 2, 3)) == [6, 7, 7]


def test_equal_times_split_evenly_and_ties_go_to_the_first_name():
    teams = [0, 1]
    pool = _pool(3, 3, 3, 3)  # 6 slots over 4 reviewers

    result = plan(teams, pool, _everyone(teams, pool), {})

    load = _load(result)
    assert sorted(load.values()) == [1, 1, 2, 2]
    assert load[0] == 2 and load[1] == 2  # ties: fewest assignments, then name


def test_existing_assignments_count_toward_three_and_are_not_duplicated():
    teams = [0, 1]
    pool = _pool(3, 3, 3, 3)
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

    assert again.assignments == [] and again.short == {}


def test_reviewers_outside_the_pool_count_as_existing_reviews():
    teams = [0]
    pool = _pool(3, 3)
    existing = {0: {"someone added by hand", "another"}}

    result = plan(teams, pool, _everyone(teams, pool), existing)

    assert result.assignments == [(0, 0)]
    assert result.short == {}


def test_an_existing_assignment_lowers_a_reviewers_new_share():
    teams = [0, 1, 2, 3]
    pool = _pool(3, 3)  # two reviewers; each team needs 3 so one of them is always short
    existing = {0: {0}, 1: {0}, 2: {0}, 3: {0}}

    result = plan(teams, pool, _everyone(teams, pool), existing)

    # R0 already reviews every team; only R1 is added, and each team still lacks one.
    assert sorted(result.assignments) == [(0, 1), (1, 1), (2, 1), (3, 1)]
    assert result.short == {0: 1, 1: 1, 2: 1, 3: 1}


def test_teams_with_too_few_eligible_reviewers_are_reported_short():
    teams = [0, 1]
    pool = _pool(3, 3, 3)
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
