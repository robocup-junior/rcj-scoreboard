"""Shared helpers turning a referee's match assignments into display
buckets (upcoming / unscheduled / past). Used by the public per-referee
schedule view, the per-tournament "my matches" view, and the home-page
"your upcoming matches" section.
"""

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
    """MatchReferee rows for the given referees, joined for display."""
    return MatchReferee.objects.filter(referee_id__in=referee_ids).select_related(
        "match",
        "match__venue",
        "match__home_team",
        "match__away_team",
        "match__stage",
        "match__stage__league",
        "referee",
        "referee__tournament",
    )


def partition_assignments(assignments):
    """Split MatchReferee rows into (upcoming, unscheduled, past).

    Upcoming = SCHEDULED with a start, ordered soonest-first.
    Unscheduled = SCHEDULED without a start.
    Past = terminal statuses, ordered most-recent-first (null start last).
    """
    upcoming, unscheduled, past = [], [], []
    for a in assignments:
        match = a.match
        if match.status in _TERMINAL_STATUSES:
            past.append(a)
        elif match.scheduled_start is None:
            unscheduled.append(a)
        else:
            upcoming.append(a)
    upcoming.sort(key=lambda a: a.match.scheduled_start)
    # None starts sort last in the most-recent-first past list.
    past.sort(
        key=lambda a: (a.match.scheduled_start is not None, a.match.scheduled_start),
        reverse=True,
    )
    return upcoming, unscheduled, past
