"""Whether a referee may keep the matches they are assigned to when their terms change: whether
they are active, the leagues they may referee, or the hours they gave."""

import zoneinfo
from collections import defaultdict

from core.people.availability import format_window
from soccer.models import Match, MatchReferee, Referee
from soccer.schedule.timing import effective_match_duration


def assignment_problems(
    changes: dict[Referee, dict],
) -> dict[Referee, dict[MatchReferee, list[str]]]:
    """How ``changes`` would break each referee's assignments to matches still to play, by the
    rules of ``MatchReferee._first_problem``: ``{referee: {assignment: messages}}``, empty for a
    referee whose assignments all stay valid.

    ``changes`` gives each referee's new terms: ``active``, ``league_ids`` and ``windows`` (aware
    ``(start, end)`` pairs). One left out stays as stored. Only problems the change introduces
    count: the Assign button and the CatiGoal import skip these checks, so an assignment may
    break the rules already.
    """
    assignments = defaultdict(list)
    for assignment in MatchReferee.objects.filter(
        referee__in=changes, match__status=Match.Status.SCHEDULED
    ).select_related(
        "match__stage__league__tournament__schedule_template",
        "match__stage__league__schedule_overrides",
    ):
        assignments[assignment.referee_id].append(assignment)
    found = {}
    for referee, change in changes.items():
        found[referee] = broken = {}
        if not assignments[referee.pk]:
            continue
        stored = {
            "active": referee.active,
            "league_ids": [row.league_id for row in referee.league_eligibilities.all()],
            "windows": [(w.starts_at, w.ends_at) for w in referee.person.availability.all()],
        }
        for assignment in assignments[referee.pk]:
            before = _problems(referee, assignment.match, **stored)
            after = _problems(referee, assignment.match, **{**stored, **change})
            if new := [problem for problem in after if problem not in before]:
                broken[assignment] = new
    return found


def _problems(referee, match, *, active, league_ids, windows) -> list[str]:
    prefix = f"{referee.person.full_name} is assigned to {match.code} but would no longer be"
    problems = []
    if not active:
        problems.append(f"{prefix} active")
    if match.scheduled_start is not None:
        start = match.scheduled_start
        end = start + effective_match_duration(match)
        if not any(opens <= start and closes >= end for opens, closes in windows):
            tz = zoneinfo.ZoneInfo(match.stage.league.tournament.timezone)
            problems.append(f"{prefix} available {format_window(start, end, tz)}")
    if match.stage.league_id not in league_ids:
        problems.append(f"{prefix} eligible for {match.stage.league.abbrev}")
    return problems
