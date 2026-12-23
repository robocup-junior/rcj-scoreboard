"""The configured transition time is the clear time a team needs between its calendar items.

0 means back-to-back is fine (not the 15 minute default); any other value, default or not, is
the gap below which the clash warning appears. Covers the three consumers of ``transition_of``:
the clash probe, the planner and the interview scheduler. (Scheduling clash warnings only; this
has nothing to do with notification delivery.)
"""

import datetime
from types import SimpleNamespace

import pytest

from core import audience
from core.team_events import planner
from core.team_events.service import TEAM_GAME, TEAM_TRANSITION
from core.team_events.writes import probe_items, transition_of
from core.tests.factories import TeamFactory
from interviews import schedule as sch
from soccer.schedule.timing import effective_match_duration
from soccer.tests.factories import MatchFactory

UTC = datetime.UTC
TRANSITIONS = [0, 5, 15, 30]


def minutes(n):
    return datetime.timedelta(minutes=n)


def at(tournament, hour, minute=0):
    return datetime.datetime.combine(tournament.start_date, datetime.time(hour, minute), tzinfo=UTC)


def _set_transition(tournament, value):
    template = tournament.schedule_template
    template.transition_minutes = value
    template.save()


# --- the fallback (pure) ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("tournament", "expected"),
    [
        (SimpleNamespace(), 15),  # no template
        (SimpleNamespace(schedule_template=SimpleNamespace(transition_minutes=None)), 15),  # unset
        *[
            (SimpleNamespace(schedule_template=SimpleNamespace(transition_minutes=m)), m)
            for m in TRANSITIONS
        ],
    ],
)
def test_transition_of_is_the_configured_value_and_15_only_when_absent(tournament, expected):
    assert transition_of(tournament) == minutes(expected)


# --- consumer 1: the clash probe ---------------------------------------------------------------


def _probe(tournament, team, start, length=10):
    data = {
        "name": "Interview",
        "kind": "interview",
        "audience": audience.from_values([f"t:{team.pk}"], tournament),
    }
    item = {"start": start, "end": start + minutes(length), "tables": []}
    return probe_items(tournament, data, [item])[0]


def _kinds(warnings):
    return [w.kind for w in warnings]


# (transition, gap in minutes): just below and exactly at the transition, and one above it for the
# zero and the default. A gap below 0 would be an overlap, which is its own check.
GAPS = [(t, g) for t in TRANSITIONS for g in (t - 1, t) if g >= 0] + [(0, 1), (15, 16)]


def test_the_probe_warns_only_below_the_configured_gap(tournament, league):
    team = TeamFactory(league=league)
    match = MatchFactory(
        stage__league=league, home_team=team, scheduled_start=at(tournament, 10, 0)
    )
    match_end = match.scheduled_start + effective_match_duration(match)

    def warns(start):
        kinds = _kinds(_probe(tournament, team, start))
        assert TEAM_GAME not in kinds
        return TEAM_TRANSITION in kinds

    # Every gap after the item; before it only the boundary of the default and of the zero one.
    for transition, gap in GAPS:
        _set_transition(tournament, transition)
        assert warns(match_end + minutes(gap)) == (gap < transition), ("after", transition, gap)
    for transition, gap in [(0, 0), (15, 14), (15, 15)]:
        _set_transition(tournament, transition)
        start = match.scheduled_start - minutes(gap + 10)
        assert warns(start) == (gap < transition), ("before", transition, gap)

    # An actual overlap warns whatever the transition.
    for transition in TRANSITIONS:
        _set_transition(tournament, transition)
        kinds = _kinds(_probe(tournament, team, match.scheduled_start + minutes(5)))
        assert TEAM_GAME in kinds, transition

    # Another team's match never warns: right at the end of, and in the middle of, the match.
    other = TeamFactory(league=league)
    for transition in (0, 30):
        _set_transition(tournament, transition)
        for start in (match_end, match_end - minutes(5)):
            kinds = _kinds(_probe(tournament, other, start))
            assert TEAM_TRANSITION not in kinds and TEAM_GAME not in kinds, (transition, start)


# --- consumers 2 and 3: the planner and the interview scheduler ---------------------------------


@pytest.mark.sweep
def test_the_planner_and_the_interviews_leave_the_configured_gap_after_a_busy_team(tournament):
    for transition in TRANSITIONS:
        _set_transition(tournament, transition)
        busy = {1: [(at(tournament, 9), at(tournament, 9, 30))]}
        got = planner.place_per_team(
            [1, 2],
            minutes(10),
            start=at(tournament, 9),
            busy_by_team=busy,
            transition=transition_of(tournament),
        )
        by_team = {s.team: s.start for s in got}
        assert by_team[1] == at(tournament, 9, 30) + minutes(transition), transition
        # A team with nothing busy is never held back (the cursor only moves forward).
        assert by_team[2] >= by_team[1]

        interviews_busy = sch.Busy(
            items={1: [(at(tournament, 9), at(tournament, 9, 30))]},
            transition=transition_of(tournament),
        )
        group = sch.Group(interviews=(1,), teams=(1,), interviewers=(), length=minutes(10))
        window = {7: [(at(tournament, 9), at(tournament, 12))]}
        placed, failed = sch.place_groups([group], window, interviews_busy)
        assert failed == []
        assert placed[0].start == at(tournament, 9, 30) + minutes(transition), transition
