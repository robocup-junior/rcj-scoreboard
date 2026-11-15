"""Write-time context of soccer's robot, module and inspection audit entries (#399).

``core.activity_tags`` names these functions in ``Tags.write_context``. Each returns markers
for the entry: ``context`` (``gameplay`` or ``setup``, which decides the category of a
contextual model) and ``context_match`` (the match the action happened during, so the line
shows when filtering for that game). An explicit ``audit_context`` marker, such as the
referee API's, wins over what is derived here.
"""

import datetime

from django.core.exceptions import ObjectDoesNotExist
from django.db.models import Q
from django.db.models.signals import pre_delete
from django.dispatch import receiver
from django.utils import timezone

from core.activity_tags import GAMEPLAY, SETUP
from inspection.models import Inspection
from inspection.removal import register_occasion_kind, removed_with
from soccer.inspection_gate import match_occasion, match_pk
from soccer.models import Match
from soccer.scheduling import effective_match_duration


def _match_marker(match) -> dict:
    return {"context_match": {"id": match.pk, "code": match.code}}


def _day_context(tournament, date: datetime.date | None, match=None) -> dict:
    """Gameplay for an inspection (or photo) done for a match, or on a day of the tournament
    (the begin-of-day inspection); setup otherwise (a day outside the event)."""
    if match is not None:
        return {"context": GAMEPLAY, **_match_marker(match)}
    on_a_day = date is not None and tournament.start_date <= date <= tournament.end_date
    return {"context": GAMEPLAY if on_a_day else SETUP}


register_occasion_kind("match", Match, match_pk)


def _occasion_match(inspection):
    """The match a pre-game inspection was recorded for, if it still exists."""
    pk = match_pk(inspection.occasion)
    return Match.objects.filter(pk=pk).first() if pk is not None else None


def inspection_context(inspection) -> dict:
    cause = removed_with(inspection)  # a cascade: the entry names what removed it
    try:
        tournament = inspection.robot.team.league.tournament
        # An occasion is a pre-game inspection: gameplay, and it involves that match.
        context = _day_context(tournament, inspection.inspection_date, _occasion_match(inspection))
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


@receiver(pre_delete, sender=Match, dispatch_uid="soccer_match_takes_its_inspections")
def _match_takes_its_inspections(sender, instance, **kwargs):
    """A pre-game inspection belongs to its match and goes with it (each row is audit logged).

    Connected after the removal markers above, so the entries can say the match removed them."""
    for inspection in Inspection.objects.filter(occasion=match_occasion(instance)):
        inspection.delete()
