"""Split a referee's assignments into upcoming / unscheduled / past display buckets."""

from soccer.models import Match, MatchReferee, Referee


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


def published_assignments(referee_ids, *match_related) -> list:
    """The referees' assignments as the published version has them (P-3, PB-044, PB-045).

    What a referee reads as "my next matches" and in their calendar feed follows the published
    version; the staff scheduling pages keep the working values. A match whose published
    snapshot lists its referees is assigned as the snapshot says, roles included, so assigning
    or removing a referee on a published match shows only once it is published, as in the
    notifications (V8-10). Other matches (internal ones, and snapshots written before referees
    were part of them) read the live assignments. Every match reads as published
    (:func:`soccer.publish.snapshot.published_view`); an assignment only the snapshot still has
    is an unsaved ``MatchReferee``. ``match_related`` adds ``select_related`` paths from the
    match.
    """
    from soccer.publish.snapshot import published_view

    referee_ids = set(referee_ids)
    live = referee_assignments_qs(referee_ids).select_related(
        *(f"match__{path}" for path in match_related)
    )
    snapshots = Match.objects.filter(
        stage__league__tournament__in=Referee.objects.filter(pk__in=referee_ids).values(
            "tournament"
        ),
        published_snapshot__has_key="referees",
    ).values_list("pk", "published_snapshot")
    decided = set()  # matches whose snapshot says who referees them
    roles = {}  # (match pk, referee pk) -> role, as published
    for match_id, snap in snapshots:
        decided.add(match_id)
        for referee_id, role in snap["referees"]:
            if referee_id in referee_ids:
                roles[match_id, referee_id] = role
    assignments = []
    for assignment in live:
        if assignment.match_id not in decided:
            assignments.append(assignment)
        elif (key := (assignment.match_id, assignment.referee_id)) in roles:
            assignment.role = roles.pop(key)
            assignments.append(assignment)
    if roles:  # assignments removed since the last publish
        matches = Match.objects.select_related(
            "field", "home_team", "away_team", "stage__league", *match_related
        ).in_bulk({match_id for match_id, _ in roles})
        referees = Referee.objects.select_related("tournament").in_bulk(
            {referee_id for _, referee_id in roles}
        )
        assignments += [
            MatchReferee(match=matches[match_id], referee=referees[referee_id], role=role)
            for (match_id, referee_id), role in roles.items()
        ]
        assignments.sort(key=lambda a: (a.match_id, a.referee_id))
    views = {v.pk: v for v in published_view([a.match for a in assignments])}
    for assignment in assignments:
        assignment.match = views[assignment.match_id]
    return assignments
