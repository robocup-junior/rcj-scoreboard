"""A withdrawn team's open matches (ISS-6, ISS-7): what the organizer still has to decide.

Withdrawing is manual and changes nothing else: no match is forfeited, moved or cancelled
for the organizer. A match is open while it is scheduled (not played, forfeited or cancelled)
and not a bye. The withdrawal page lists these, and an urgent to-do stays until none is left.
"""

from django.db.models import Q

from soccer.models import Match


def open_matches_of(team_id, stage):
    """The ``stage`` matches of ``team_id`` that still need a decision, earliest first."""
    return list(
        Match.objects.filter(stage=stage, status=Match.Status.SCHEDULED, is_bye=False)
        .filter(Q(home_team_id=team_id) | Q(away_team_id=team_id))
        .select_related("stage__league__tournament", "home_team", "away_team")
        .order_by("scheduled_start", "number", "pk")
    )
