"""The clearance of a match that starts before one that decides its teams has ended.

It is an amber warning where matches are placed, but such a match goes no further without a
clearance: it is not published (``soccer.publish.matches``), and its to-do says so. The clearance is
the to-do's dismissal (``TodoDismissal``: who, when), which only organizers and the committee may
give (``core.setup.todo.can_dismiss``). It holds for the two planned times: another time needs a new
one.

What counts for publishing is what the public would see (``uncleared``): a pair that is early only
because one of the two matches is published without the other has no clearance, and the two are
to be published together.

It never stops a referee: when the earlier match has its result, both teams are known and the match
is no early start any more. Until then no result can be saved, as the teams are missing.

An import and the demo publish without asking (``soccer.publish.matches.publish_quietly``): their
schedule is public elsewhere already. The to-do names such a match all the same.
"""

from __future__ import annotations

from core.models import TodoDismissal
from soccer.models import Match
from soccer.publish.snapshot import published_view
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


def _early(matches) -> list:
    """The early starts among those of ``matches`` that are still to be played and have a time."""
    return problems.early_starts(
        [m for m in matches if m.status == Match.Status.SCHEDULED and m.scheduled_start]
    )


def uncleared(tournament, going) -> dict[int, tuple[Match, Match, bool]]:
    """``{match id: (waiting match, the match it waits for, together)}`` for those of ``going`` (the
    matches a publish would change for the public) that may not be published.

    Judged on what the public would see afterwards: the working values of what goes out, the
    published snapshot of every other published match. A match that is not public counts with its
    planned values, but only as the match that another one waits for. The waiting match of an early
    pair is held without a clearance; the earlier one only if it would show a public pair early at
    times that the public does not see yet. A held match keeps its old public state, so this
    repeats until nothing more is held. ``together``: the pair is early only because one of the two
    goes out without the other, so no clearance can help."""
    wanted = {m.pk for m in going}
    if not wanted:
        return {}
    matches = list(
        Match.objects.filter(
            stage__league__tournament=tournament,
            status__in=(Match.Status.SCHEDULED, Match.Status.CANCELLED),
            is_bye=False,
        )
        .select_related(
            "field",
            "stage__soccer_config",
            "stage__league__tournament__schedule_template",
            "stage__league__schedule_overrides",
        )
        .order_by("scheduled_start", "pk")
    )
    planned = {(p.match.pk, p.other.pk): full_key(p) for p in _early(matches)}
    cleared = set()
    if planned:
        cleared = set(
            TodoDismissal.objects.filter(
                tournament=tournament, key__in=set(planned.values())
            ).values_list("key", flat=True)
        )
    public = {v.pk: v for v in published_view([m for m in matches if m.is_published])}
    already = {full_key(p) for p in _early(public.values())}
    held = {}
    while True:
        out = wanted - held.keys()
        after = [m if m.pk in out else public.get(m.pk, m) for m in matches]
        bad = []
        for problem in _early(after):
            pair = problem.match.pk, problem.other.pk
            if pair[0] not in out and pair[0] not in public:
                continue
            # A clearance is for the planned times, so it says nothing about any others.
            key = full_key(problem)
            if planned.get(pair) == key and key in cleared:
                continue
            together = pair not in planned or planned[pair] in cleared
            bad.append((pair, key, (problem.match, problem.other, together)))
        new = {waiting: found for (waiting, _), _, found in bad if waiting in out}
        # One whose earlier match is held in this same step is judged again with what that one
        # keeps in public.
        new = {pk: found for pk, found in new.items() if found[1].pk not in new} or new
        # The earlier matches only once no waiting one is left to hold: holding that one may be
        # enough.
        if not new:
            new = {
                feeder: found
                for (_, feeder), key, found in bad
                if feeder in out and key not in already
            }
        if not new:
            return held
        held.update(new)
