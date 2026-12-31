"""The clearance of a match that starts before one that decides its teams has ended.

It is an amber warning where matches are placed, but such a match goes no further without a
clearance: it is not published (``soccer.publish.matches``), and its to-do says so. The clearance is
the to-do's dismissal (``TodoDismissal``: who, when), which only organizers and the committee may
give (``core.setup.todo.can_dismiss``). It holds for the two planned times: another time needs a new
one.

It never stops a referee: when the earlier match has its result, both teams are known and the match
is no early start any more. Until then no result can be saved, as the teams are missing.

An import and the demo publish without asking (``soccer.publish.matches.publish_quietly``): their
schedule is public elsewhere already. The to-do names such a match all the same.
"""

from __future__ import annotations

from core.models import TodoDismissal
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


def uncleared(tournament, matches) -> dict[int, tuple[Match, Match]]:
    """``{match id: (waiting match, the match it waits for)}`` for those of ``matches`` that may
    not be published: they start too early without a clearance, or a new time of theirs would make
    a match early that is public already."""
    wanted = {m.pk for m in matches if m.status == Match.Status.SCHEDULED and m.scheduled_start}
    if not wanted:
        return {}
    early = problems.early_starts(
        [m for m in problems.matches_to_play(tournament) if m.scheduled_start]
    )
    if not early:
        return {}
    cleared = set(
        TodoDismissal.objects.filter(
            tournament=tournament, key__in={full_key(p) for p in early}
        ).values_list("key", flat=True)
    )
    held = {}
    for problem in early:
        if full_key(problem) in cleared:
            continue
        pair = problem.match, problem.other
        if problem.match.pk in wanted:
            held.setdefault(problem.match.pk, pair)
        if problem.other.pk in wanted and problem.match.is_published:
            held.setdefault(problem.other.pk, pair)
    return held
