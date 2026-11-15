"""Write-time context of the inspection audit entries (#399).

``core.activity_tags`` names these functions in ``Tags.write_context``. Each returns markers
for the entry: ``context`` (``gameplay`` or ``setup``, which decides the category of a
contextual model) and ``context_match`` (the match or run the action happened for, so the line
shows when filtering for that game). An explicit ``audit_context`` marker, such as the
referee API's, wins over what is derived here.
"""

import datetime

from django.core.exceptions import ObjectDoesNotExist

from core.activity_tags import GAMEPLAY, SETUP
from inspection.removal import removed_with
from inspection.sports import hooks_of_key


def _day_context(tournament, date: datetime.date | None, occasion=None) -> dict:
    """Gameplay for an inspection (or photo) done for an occasion (a match, a run), or on a day
    of the tournament (the begin-of-day inspection); setup otherwise (a day outside the event).
    ``occasion`` is ``(kind, row)``."""
    if occasion is not None:
        kind, row = occasion
        return {"context": GAMEPLAY, **kind.marker(row)}
    on_a_day = date is not None and tournament.start_date <= date <= tournament.end_date
    return {"context": GAMEPLAY if on_a_day else SETUP}


def _occasion_row(inspection):
    """``(kind, row)`` of the match or run a pre-game inspection was recorded for, if it still
    exists."""
    kind = hooks_of_key(inspection.occasion)
    row = kind.get(inspection.occasion) if kind is not None else None
    return None if row is None else (kind, row)


def inspection_context(inspection) -> dict:
    cause = removed_with(inspection)  # a cascade: the entry names what removed it
    try:
        tournament = inspection.robot.team.league.tournament
        # An occasion is a pre-game inspection: gameplay, and it involves that match or run.
        context = _day_context(tournament, inspection.inspection_date, _occasion_row(inspection))
    except ObjectDoesNotExist:  # a parent went first: keep what the cascade tells us
        if cause is None:
            raise
        context = {}
    return {**context, "removed_with": cause} if cause else context


def result_context(result) -> dict:
    return inspection_context(result.inspection)


def condition_context(condition) -> dict:
    return inspection_context(condition.inspection)


def photo_context(photo) -> dict:
    team = photo.robot.team if photo.robot_id else photo.team
    return _day_context(team.league.tournament, photo.photo_date)
