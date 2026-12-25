"""#382 S3: the CP-SAT model on small instances a person can check by hand.

Pure: no database. One worker, a fixed seed and a work-based (deterministic) limit keep every
run reproducible whatever the machine's load; the wall-clock limit is only a generous backstop.
"""

import datetime
import time
from decimal import Decimal

import pytest

pytest.importorskip("ortools")

from soccer.refplan.model import (
    LunchWindow,
    PlanInput,
    PMatch,
    PRef,
    Weights,
    plan,
)
from tests.facets import facet

DAY = datetime.datetime(2026, 5, 1, 9, 0, tzinfo=datetime.UTC)
MIN = datetime.timedelta(minutes=1)
DETERMINISTIC_LIMIT = 60.0  # solver work units: far more than these instances need
BACKSTOP_SECONDS = 300.0  # wall clock: only so a hung solve cannot stall the suite forever
DETERMINISTIC_BIG_DAY = 1.0  # solver work units for one 144-match day (about 8 s here)


def at(minutes):
    return DAY + minutes * MIN


def match(i, start, length=30, importance=0.2, lo=1, hi=2, league=None):
    return PMatch(i, at(start), at(start + length), importance, lo, hi, league)


def ref(i, grade=None):
    return PRef(i, None if grade is None else Decimal(str(grade)))


def everyone(matches, refs):
    return {(r.id, m.id) for r in refs for m in matches}


def run(matches, refs, allowed=None, **extra):
    data = PlanInput(
        matches=matches,
        referees=refs,
        allowed=everyone(matches, refs) if allowed is None else allowed,
        workers=1,
        deterministic_limit=DETERMINISTIC_LIMIT,
        time_limit=BACKSTOP_SECONDS,
        **extra,
    )
    return plan(data)


def members(result, match_id):
    return sorted(r for r, _role in result.assignments[match_id])


def facet_every_match_gets_its_minimum_when_enough_referees_exist():
    matches = [match(1, 0, lo=2, hi=2), match(2, 0, lo=2, hi=2)]
    refs = [ref(i, 2) for i in range(1, 5)]
    result = run(matches, refs)
    assert result.found and result.understaffed == []
    assert len(members(result, 1)) == len(members(result, 2)) == 2
    assert set(members(result, 1)).isdisjoint(members(result, 2))  # simultaneous: no overlap


def facet_exactly_the_minimum_available_still_staffs_every_match():
    matches = [match(1, 0, lo=2, hi=3), match(2, 0, lo=1, hi=3), match(3, 60, lo=3, hi=3)]
    refs = [ref(i) for i in range(1, 4)]
    result = run(matches, refs)
    assert result.understaffed == []
    assert [len(members(result, m)) for m in (1, 2, 3)][2] == 3
    assert len(members(result, 1)) + len(members(result, 2)) == 3


def facet_a_match_that_cannot_be_staffed_is_placed_short_and_reported():
    matches = [match(1, 0, lo=2, hi=2), match(2, 0, lo=2, hi=2)]
    refs = [ref(1, 3), ref(2, 3), ref(3, 3)]
    result = run(matches, refs)
    assert result.found
    assert sum(len(v) for v in result.assignments.values()) == 3  # everyone is used
    [(short_match, have, need)] = result.understaffed
    assert (have, need) == (1, 2) and len(members(result, short_match)) == 1


def facet_a_match_nobody_can_take_is_reported_empty_and_the_rest_is_planned():
    matches = [match(1, 0, lo=1), match(2, 60, lo=1)]
    refs = [ref(1, 3)]
    result = run(matches, refs, allowed={(1, 1)})
    assert members(result, 1) == [1] and members(result, 2) == []
    assert result.understaffed == [(2, 0, 1)]


def facet_a_referee_is_never_on_two_overlapping_matches():
    matches = [match(1, 0, 40), match(2, 20, 40), match(3, 60, 40)]  # 1 and 2 overlap
    refs = [ref(1, 3), ref(2, 3)]
    result = run(matches, refs)
    assert set(members(result, 1)).isdisjoint(members(result, 2))


def facet_a_referee_busy_elsewhere_is_not_double_booked():
    matches = [match(1, 0, 40, lo=1, hi=1)]
    refs = [ref(1, 4), ref(2, 1)]
    busy = {1: [(at(10), at(50))]}  # the best referee works another match meanwhile
    result = run(matches, refs, fixed_busy=busy)
    assert members(result, 1) == [2]


def facet_only_allowed_pairs_are_used_so_a_conflicted_referee_never_gets_the_match():
    matches = [match(1, 0, lo=1, hi=1)]
    refs = [ref(1, 5), ref(2, 1)]
    result = run(matches, refs, allowed={(2, 1)})  # referee 1 conflicts with a team
    assert members(result, 1) == [2]


def facet_kept_rows_stay_whatever_the_rules_and_keep_their_role():
    matches = [match(1, 0, lo=1, hi=2)]
    refs = [ref(1, 1), ref(2, 5)]
    result = run(matches, refs, allowed={(2, 1)}, kept={(1, 1): "assistant"})
    rows = dict(result.assignments[1])
    assert rows[1] == "assistant" and 1 in rows


def facet_no_match_gets_more_than_its_maximum_and_never_more_than_5():
    matches = [match(1, 0, importance=1.0, lo=1, hi=5)]
    refs = [ref(i, 3 + i / 10) for i in range(1, 11)]
    weights = Weights(importance_extra=100_000, workload=0)  # extras are very attractive
    result = run(matches, refs, weights=weights)
    assert len(members(result, 1)) == 5
    result = run([match(1, 0, importance=1.0, lo=1, hi=2)], refs, weights=weights)
    assert len(members(result, 1)) == 2


def facet_every_match_gets_an_experienced_referee_when_enough_exist():
    matches = [match(i, 0, lo=2, hi=2) for i in (1, 2, 3)]
    refs = [ref(1, 4), ref(2, 3.5), ref(3, 3), ref(4, 0.5), ref(5, 1), ref(6)]
    grades = {r.id: r.grade for r in refs}
    result = run(matches, refs)
    for m in (1, 2, 3):
        assert any((grades[r] or 0) >= 3 for r in members(result, m)), m


def facet_the_best_composition_goes_to_the_most_important_match():
    # very experienced (4.5), two experienced, three newcomers; a final and a group match.
    refs = [ref(1, 4.5), ref(2, 3.5), ref(3, 3.2), ref(4, 1), ref(5, 0.5), ref(6)]
    final = match(1, 0, importance=1.0, lo=1, hi=3)
    group = match(2, 60, importance=0.2, lo=1, hi=3)
    result = run([final, group], refs)
    grades = {r.id: r.grade for r in refs}

    def kinds(ids):
        return sorted(
            "V" if (grades[i] or 0) >= 4 else "E" if (grades[i] or 0) >= 3 else "N" for i in ids
        )

    assert kinds(members(result, 1)) == ["E", "N", "V"]  # {very exp + exp + newcomer}
    assert kinds(members(result, 2)) != kinds(members(result, 1))


def facet_the_composition_ranking_prefers_two_experienced_and_a_newcomer_over_one_and_three():
    refs = [ref(1, 3.5), ref(2, 3.2), ref(3, 3.1), ref(4, 1), ref(5, 0.5), ref(6)]
    only = match(1, 0, importance=1.0, lo=1, hi=4)
    result = run([only], refs, weights=Weights(workload=0, importance_extra=0))
    grades = {r.id: r.grade for r in refs}
    experienced = [r for r in members(result, 1) if (grades[r] or 0) >= 3]
    newcomers = [r for r in members(result, 1) if (grades[r] or 0) < 3]
    assert len(experienced) >= 2 and len(newcomers) >= 1


def facet_match_counts_stay_within_one_of_each_other():
    matches = [match(i, (i - 1) * 60, lo=1, hi=1) for i in range(1, 8)]
    refs = [ref(1, 5), ref(2, 3), ref(3, 1)]
    # Needing an experienced referee on every match outweighs evenness by design, so switch
    # that goal off to see the workload term alone.
    result = run(matches, refs, weights=Weights(experienced=0))
    counts = [result.counts.get(r.id, 0) for r in refs]
    assert sum(counts) == 7 and max(counts) - min(counts) <= 1


def facet_a_referee_who_can_take_fewer_matches_gets_a_smaller_share():
    matches = [match(i, (i - 1) * 60, lo=1, hi=1) for i in range(1, 9)]
    refs = [ref(1, 2), ref(2, 2)]
    allowed = {(1, m.id) for m in matches} | {(2, m.id) for m in matches[:4]}
    result = run(matches, refs, allowed=allowed)
    assert result.counts[2] <= result.counts[1]
    assert result.counts[1] + result.counts[2] == 8


def facet_a_lunch_slot_is_kept_free_when_the_referees_allow_it():
    lunch = LunchWindow(at(180), at(240))  # 12:00-13:00
    matches = [match(1, 180, 30, lo=1, hi=1), match(2, 210, 30, lo=1, hi=1)]
    refs = [ref(1, 2), ref(2, 2)]
    weights = Weights(workload=0, lunch=5_000, long_run=0, importance_extra=0)
    result = run(matches, refs, lunch=[lunch], weights=weights)
    assert members(result, 1) != members(result, 2)  # each keeps a free half hour


def facet_no_long_run_of_back_to_back_matches_when_it_can_be_avoided():
    matches = [match(i, (i - 1) * 30, 30, lo=1, hi=1) for i in range(1, 7)]
    refs = [ref(1, 2), ref(2, 2)]
    weights = Weights(workload=0, long_run=1_000, importance_extra=0)
    result = run(matches, refs, weights=weights)
    owner = {m.id: members(result, m.id)[0] for m in matches}
    for i in range(1, 5):
        assert len({owner[i], owner[i + 1], owner[i + 2]}) > 1, owner


def facet_replanning_keeps_an_unpinned_assignment_when_moving_it_gains_nothing():
    matches = [match(1, 0, lo=1, hi=1), match(2, 60, lo=1, hi=1)]
    refs = [ref(1, 2), ref(2, 2)]
    result = run(matches, refs, roles={(1, 1): "main", (2, 2): "main"})
    assert members(result, 1) == [1] and members(result, 2) == [2]


def facet_the_main_referee_is_the_highest_grade():
    matches = [match(1, 0, importance=1.0, lo=2, hi=2)]
    refs = [ref(1, 2), ref(2, 4.5)]
    result = run(matches, refs)
    assert dict(result.assignments[1]) == {2: "main", 1: "assistant"}


def facet_a_work_limit_returns_the_best_plan_found_and_the_same_one_every_time(
    match_count=10, ref_count=6
):
    matches = [
        match(i, (i // 4) * 40, lo=2, hi=3, importance=(i % 7) / 7)
        for i in range(1, match_count + 1)
    ]
    refs = [ref(i, (i % 10) / 2) for i in range(1, ref_count + 1)]
    allowed = everyone(matches, refs)

    def limited():
        return plan(
            PlanInput(
                matches=matches,
                referees=refs,
                allowed=allowed,
                workers=1,
                deterministic_limit=1.0,  # allow presolve and a feasible plan on supported wheels
                time_limit=BACKSTOP_SECONDS,
            )
        )

    first, second = limited(), limited()
    assert first.found and set(first.assignments) == {m.id for m in matches}
    assert first.assignments == second.assignments
    assert first.status == second.status


def facet_the_time_budget_includes_building_the_model():
    matches = [match(i, i * 30, lo=1, hi=1) for i in range(1, 6)]
    refs = [ref(1, 2), ref(2, 2)]
    result = plan(
        PlanInput(
            matches=matches,
            referees=refs,
            allowed=everyone(matches, refs),
            workers=1,
            time_limit=0.01,  # below the 1 s floor: the solver still gets a usable second
            deterministic_limit=DETERMINISTIC_LIMIT,
        )
    )
    assert result.found


def _big_event_day(day, referees, fixed_count):
    """One day of a big event: 24 half-hour slots on 6 tables, 2 to 3 referees a match."""
    start = datetime.datetime(2026, 5, 1 + day, 9, 0, tzinfo=datetime.UTC)
    matches = [
        PMatch(
            1000 * (day + 1) + slot * 6 + table,
            start + slot * 30 * MIN,
            start + (slot * 30 + 25) * MIN,
            importance=((slot * 6 + table) % 10) / 10,
            min_refs=2,
            max_refs=3,
            league_id=1,
        )
        for slot in range(24)
        for table in range(6)
    ]
    return PlanInput(
        matches=matches,
        referees=referees,
        allowed={(r.id, m.id) for r in referees for m in matches},
        fixed_count=dict(fixed_count),
        lunch=[LunchWindow(start + 180 * MIN, start + 240 * MIN)],
        # Work-based stop, as in the rest of this file, so the quality reached does not
        # depend on machine load. The wall clock is only a generous backstop.
        deterministic_limit=DETERMINISTIC_BIG_DAY,
        time_limit=BACKSTOP_SECONDS,
        workers=4,
    )


def facet_a_big_event_is_planned_one_day_at_a_time_within_the_time_cap():
    """A big event does not solve in one go; each day (144 matches) does, earlier days fixed."""
    referees = [ref(i, (i % 10) / 2) for i in range(1, 61)]
    fixed_count: dict[int, int] = {}
    for day in range(2):
        data = _big_event_day(day, referees, fixed_count)
        started = time.monotonic()
        result = plan(data)
        assert result.found, (day, result.status)
        assert (
            time.monotonic() - started < data.time_limit
        )  # far inside the backstop, even on a busy machine
        assert len(result.understaffed) <= 7, (day, result.understaffed[:3])
        # an understaffed match may come back with fewer referees than its minimum, even none:
        # check the structure, not how far the search got
        assert all(len(rows) <= 3 for rows in result.assignments.values())
        needed = {m.id: m.min_refs for m in data.matches}
        short = {m_id for m_id, rows in result.assignments.items() if len(rows) < needed[m_id]}
        assert short == {m_id for m_id, _got, _need in result.understaffed}
        for r_id, n in result.counts.items():  # earlier days count as fixed context
            fixed_count[r_id] = fixed_count.get(r_id, 0) + n
        assert len(result.assignments) == 144


# --- R32: a referee who can but does not want a league is used with a lower preference ----------


def facet_a_referee_who_wants_the_league_is_preferred_over_one_who_only_can():
    matches = [match(1, 0, lo=1, hi=1)]
    refs = [ref(1, 2), ref(2, 2)]
    weights = Weights(workload=0, importance_extra=0, preference=500)
    result = run(matches, refs, unwanted={(1, 1)}, weights=weights)
    assert members(result, 1) == [2]
    result = run(matches, refs, unwanted={(2, 1)}, weights=weights)
    assert members(result, 1) == [1]


def facet_a_can_only_referee_is_still_used_when_nobody_else_can_take_the_match():
    matches = [match(1, 0, lo=1, hi=1)]
    refs = [ref(1, 2)]
    result = run(matches, refs, unwanted={(1, 1)})
    assert result.understaffed == [] and members(result, 1) == [1]


def facet_wishes_do_not_outweigh_staffing_a_match():
    matches = [match(1, 0, lo=2, hi=2)]
    refs = [ref(1, 2), ref(2, 2)]
    result = run(matches, refs, unwanted={(1, 1), (2, 1)})
    assert result.understaffed == [] and members(result, 1) == [1, 2]


@pytest.mark.django_db
def test_scenarios():
    """Facets of one world: each block runs in a rolled-back savepoint, so setup is built once."""
    with facet():  # every_match_gets_its_minimum_when_enough_referees_exist
        facet_every_match_gets_its_minimum_when_enough_referees_exist()
    with facet():  # exactly_the_minimum_available_still_staffs_every_match
        facet_exactly_the_minimum_available_still_staffs_every_match()
    with facet():  # a_match_that_cannot_be_staffed_is_placed_short_and_reported
        facet_a_match_that_cannot_be_staffed_is_placed_short_and_reported()
    with facet():  # a_match_nobody_can_take_is_reported_empty_and_the_rest_is_planned
        facet_a_match_nobody_can_take_is_reported_empty_and_the_rest_is_planned()
    with facet():  # a_referee_is_never_on_two_overlapping_matches
        facet_a_referee_is_never_on_two_overlapping_matches()
    with facet():  # a_referee_busy_elsewhere_is_not_double_booked
        facet_a_referee_busy_elsewhere_is_not_double_booked()
    with facet():  # only_allowed_pairs_are_used_so_a_conflicted_referee_never_gets_the_match
        facet_only_allowed_pairs_are_used_so_a_conflicted_referee_never_gets_the_match()
    with facet():  # kept_rows_stay_whatever_the_rules_and_keep_their_role
        facet_kept_rows_stay_whatever_the_rules_and_keep_their_role()
    with facet():  # no_match_gets_more_than_its_maximum_and_never_more_than_5
        facet_no_match_gets_more_than_its_maximum_and_never_more_than_5()
    with facet():  # every_match_gets_an_experienced_referee_when_enough_exist
        facet_every_match_gets_an_experienced_referee_when_enough_exist()
    with facet():  # the_best_composition_goes_to_the_most_important_match
        facet_the_best_composition_goes_to_the_most_important_match()
    with (
        facet()
    ):  # the_composition_ranking_prefers_two_experienced_and_a_newcomer_over_one_and_three
        facet_the_composition_ranking_prefers_two_experienced_and_a_newcomer_over_one_and_three()
    with facet():  # match_counts_stay_within_one_of_each_other
        facet_match_counts_stay_within_one_of_each_other()
    with facet():  # a_referee_who_can_take_fewer_matches_gets_a_smaller_share
        facet_a_referee_who_can_take_fewer_matches_gets_a_smaller_share()
    with facet():  # a_lunch_slot_is_kept_free_when_the_referees_allow_it
        facet_a_lunch_slot_is_kept_free_when_the_referees_allow_it()
    with facet():  # no_long_run_of_back_to_back_matches_when_it_can_be_avoided
        facet_no_long_run_of_back_to_back_matches_when_it_can_be_avoided()
    with facet():  # replanning_keeps_an_unpinned_assignment_when_moving_it_gains_nothing
        facet_replanning_keeps_an_unpinned_assignment_when_moving_it_gains_nothing()
    with facet():  # the_main_referee_is_the_highest_grade
        facet_the_main_referee_is_the_highest_grade()
    with facet():  # a_work_limit_returns_the_best_plan_found_and_the_same_one_every_time
        facet_a_work_limit_returns_the_best_plan_found_and_the_same_one_every_time()
    with facet():  # the_time_budget_includes_building_the_model
        facet_the_time_budget_includes_building_the_model()
    with facet():  # a_referee_who_wants_the_league_is_preferred_over_one_who_only_can
        facet_a_referee_who_wants_the_league_is_preferred_over_one_who_only_can()
    with facet():  # a_can_only_referee_is_still_used_when_nobody_else_can_take_the_match
        facet_a_can_only_referee_is_still_used_when_nobody_else_can_take_the_match()
    with facet():  # wishes_do_not_outweigh_staffing_a_match
        facet_wishes_do_not_outweigh_staffing_a_match()


@pytest.mark.sweep
def test_a_work_limit_at_full_size_returns_the_same_plan_every_time():
    """40 matches and 20 referees under a work limit: about 11 s, so a sweep."""
    facet_a_work_limit_returns_the_best_plan_found_and_the_same_one_every_time(40, 20)


@pytest.mark.sweep
def test_a_big_event_is_planned_one_day_at_a_time_within_the_time_cap():
    """Two days of 144 matches: about 9 s, so a sweep."""
    facet_a_big_event_is_planned_one_day_at_a_time_within_the_time_cap()
