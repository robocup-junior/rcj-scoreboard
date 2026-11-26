"""Write-time context of soccer's module audit entries (#399).

``core.activity.tags`` names this function in ``Tags.write_context``. It returns markers for
the entry: ``context_match`` (the match the action happened during, so the line shows when
filtering for that game). An explicit ``audit_context`` marker, such as the referee API's,
wins over what is derived here. The inspection entries' context is ``inspection.activity_context``.
"""

import datetime

from django.db.models import Q
from django.utils import timezone

from soccer.inspection_gate import KIND
from soccer.models import Match
from soccer.schedule.autoplace import effective_match_duration


def match_in_progress(team_id: int | None, now=None) -> Match | None:
    """The scheduled match ``team_id`` is playing at ``now``, if any (one query)."""
    if team_id is None:
        return None
    now = now or timezone.now()
    candidates = Match.objects.filter(
        Q(home_team_id=team_id) | Q(away_team_id=team_id),
        status=Match.Status.SCHEDULED,
        scheduled_start__lte=now,
        scheduled_start__gte=now - datetime.timedelta(hours=3),
    ).select_related("stage__league")
    for match in candidates.order_by("-scheduled_start"):
        if now < match.scheduled_start + effective_match_duration(match):
            return match
    return None


def module_context(module) -> dict:
    """A module assigned or replaced while its team's match is in progress involves it."""
    if module.robot_id is None:
        return {}
    match = match_in_progress(module.robot.team_id)
    return KIND.marker(match) if match else {}
