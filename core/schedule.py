"""Split a referee's assignments into upcoming / unscheduled / past display buckets."""

from soccer.models import Match, MatchReferee

_TERMINAL_STATUSES = frozenset(
    {
        Match.Status.COMPLETED,
        Match.Status.FORFEITED,
        Match.Status.CANCELLED,
        Match.Status.WITHDRAWN_FORFEIT,
    }
)


def referee_assignments_qs(referee_ids):
    return MatchReferee.objects.filter(referee_id__in=referee_ids).select_related(
        "match",
        "match__field",
        "match__home_team",
        "match__away_team",
        "match__stage",
        "match__stage__league",
        "referee",
        "referee__tournament",
    )


def partition_assignments(assignments):
    """``(upcoming soonest-first, unscheduled, past most-recent-first with no start last)``."""
    upcoming, unscheduled, past = [], [], []
    for assignment in assignments:
        match = assignment.match
        if match.status in _TERMINAL_STATUSES:
            past.append(assignment)
        elif match.scheduled_start is None:
            unscheduled.append(assignment)
        else:
            upcoming.append(assignment)
    upcoming.sort(key=lambda a: a.match.scheduled_start)
    past.sort(
        key=lambda a: (a.match.scheduled_start is not None, a.match.scheduled_start),
        reverse=True,
    )
    return upcoming, unscheduled, past
