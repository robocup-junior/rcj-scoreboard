"""Split a referee's assignments into upcoming / unscheduled / past display buckets."""

from soccer.models import Match, MatchReferee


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
        if match.status in Match.TERMINAL_STATUSES:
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


def published_assignments(assignments) -> list:
    """The assignments with their matches as teams see them (the published snapshot, P-3).

    What a referee reads as "my next matches" follows the published version; the staff
    scheduling pages keep the working values. Matches without a snapshot read as they are.
    """
    from soccer.publish.snapshot import published_view

    assignments = list(assignments)
    views = {v.pk: v for v in published_view([a.match for a in assignments])}
    for assignment in assignments:
        assignment.match = views[assignment.match_id]
    return assignments
