"""The clearance of a match that starts before one that decides its teams has ended.

It is an amber warning where matches are placed, but such a match goes no further without a
clearance: it is not published (``soccer.publish.matches``), and its to-do says so. The clearance is
the to-do's dismissal (``TodoDismissal``: who, when), which only organizers and the committee may
give (``core.setup.todo.can_dismiss``). It holds for the two planned times: another time needs a new
one.

It never stops a referee: when the earlier match has its result, both teams are known and the match
is no early start any more. Until then no result can be saved, as the teams are missing.
"""

from __future__ import annotations

from core.models import TodoDismissal
from soccer.fixtures.single_elim import RUNNERUP_PREFIX, WINNER_PREFIX
from soccer.models import Match
from soccer.schedule import problems

STEP = "early_start"


def key(problem) -> str:
    """Of the clearance, within its league and step (``soccer.schedule.todo``)."""
    match, feeder = problem.match, problem.other
    return (
        f"{match.pk}:{feeder.pk}:{match.scheduled_start.timestamp():.0f}"
        f":{problems.end_of(feeder).timestamp():.0f}"
    )


def full_key(problem) -> str:
    return f"league:{problem.match.stage.league_id}:{STEP}:{key(problem)}"


def _feeder_codes(match) -> set[str]:
    return {
        placeholder.removeprefix(prefix)
        for placeholder in (match.home_placeholder, match.away_placeholder)
        for prefix in (WINNER_PREFIX, RUNNERUP_PREFIX)
        if placeholder.startswith(prefix)
    }


def uncleared(tournament, matches) -> dict[int, Match]:
    """``{match id: the match it has to wait for}`` for those of ``matches`` that start too early
    and have no clearance. Read only where a match waits for another one."""
    waiting = [
        m
        for m in matches
        if m.status == Match.Status.SCHEDULED and m.scheduled_start and _feeder_codes(m)
    ]
    if not waiting:
        return {}
    codes = {code for match in waiting for code in _feeder_codes(match)}
    wanted = {m.pk for m in waiting}
    rows = [
        m
        for m in problems.matches_to_play(tournament)
        if m.scheduled_start and (m.pk in wanted or m.code in codes)
    ]
    early = [p for p in problems.early_starts(rows) if p.match.pk in wanted]
    if not early:
        return {}
    cleared = set(
        TodoDismissal.objects.filter(
            tournament=tournament, key__in=[full_key(p) for p in early]
        ).values_list("key", flat=True)
    )
    return {p.match.pk: p.other for p in early if full_key(p) not in cleared}
