"""Write-time context of soccer's robot, module and inspection audit entries (#399).

``core.activity_tags`` names these functions in ``Tags.write_context``. Each returns markers
for the entry: ``context`` (``gameplay`` or ``setup``, which decides the category of a
contextual model) and ``context_match`` (the match the action happened during, so the line
shows when filtering for that game). An explicit ``audit_context`` marker, such as the
referee API's, wins over what is derived here.
"""

import datetime

from django.db.models import Q
from django.utils import timezone

from core.activity_tags import GAMEPLAY, SETUP
from soccer.models import Match
from soccer.scheduling import effective_match_duration


def _match_marker(match) -> dict:
    return {"context_match": {"id": match.pk, "code": match.code}}


def _day_context(tournament, date: datetime.date | None, for_match=None) -> dict:
    """Gameplay for an inspection (or photo) done for a match, or on a day of the tournament
    (the begin-of-day inspection); setup otherwise (a day outside the event)."""
    if for_match is not None:
        return {"context": GAMEPLAY, **_match_marker(for_match)}
    on_a_day = date is not None and tournament.start_date <= date <= tournament.end_date
    return {"context": GAMEPLAY if on_a_day else SETUP}


def inspection_context(inspection) -> dict:
    tournament = inspection.robot.team.league.tournament
    # TODO(#403): ``Inspection.for_match`` is the pre-game inspection; until that field
    # exists every inspection is a begin-of-day one.
    for_match = getattr(inspection, "for_match", None)
    return _day_context(tournament, inspection.inspection_date, for_match)


def measurement_context(measurement) -> dict:
    return inspection_context(measurement.inspection)


def photo_context(photo) -> dict:
    tournament = photo.robot.team.league.tournament
    return _day_context(tournament, photo.photo_date)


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
    return _match_marker(match) if match else {}
