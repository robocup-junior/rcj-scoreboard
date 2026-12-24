"""A withdrawn team's open matches (ISS-6, ISS-7): what the organizer still has to decide.

Withdrawing is manual and changes nothing else: no match is forfeited, moved or cancelled
for the organizer. A match is open while it is scheduled (not played, forfeited or cancelled)
and not a bye. The withdrawal page lists these, and an urgent to-do stays until none is left.
"""

from django.db.models import Q

from soccer.models import Match


def _open_matches(stage_ids, team_ids):
    return (
        Match.objects.filter(stage__in=stage_ids, status=Match.Status.SCHEDULED, is_bye=False)
        .filter(Q(home_team__in=team_ids) | Q(away_team__in=team_ids))
        .select_related("stage__league__tournament", "home_team", "away_team")
        .order_by("scheduled_start", "number", "pk")
    )


def open_matches_of(team_id, stage):
    """The ``stage`` matches of ``team_id`` that still need a decision, earliest first."""
    return list(_open_matches([stage.pk], [team_id]))


def with_open_matches(entries) -> list[tuple]:
    """``(entry, its team's open matches in that stage)`` for the ``entries`` that have any, with
    one query for all of them."""
    entries = list(entries)
    if not entries:
        return []
    found: dict[tuple[int, int | None], list] = {}
    for match in _open_matches({e.stage_id for e in entries}, {e.team_id for e in entries}):
        for team_id in (match.home_team_id, match.away_team_id):
            found.setdefault((match.stage_id, team_id), []).append(match)
    return [
        (entry, found[entry.stage_id, entry.team_id])
        for entry in entries
        if (entry.stage_id, entry.team_id) in found
    ]
