"""Helpers shared between tests, moved out of ``test_activity_tags``."""

import datetime
import zoneinfo

from auditlog.models import LogEntry
from django.contrib.contenttypes.models import ContentType

from soccer.tests import factories as soccer_factories


def _latest(obj, action=None, *, pk=None):
    """``obj``'s newest entry (of ``action``); pass ``pk`` once ``obj`` is deleted."""
    entries = LogEntry.objects.filter(
        content_type=ContentType.objects.get_for_model(obj),
        object_pk=str(obj.pk if pk is None else pk),
    )
    if action is not None:
        entries = entries.filter(action=action)
    return entries.latest("id")


def _scheduled_match(stage, **kwargs):
    """A match a referee can be assigned to: it starts on the tournament's first day."""
    tournament = stage.league.tournament
    start = datetime.datetime.combine(
        tournament.start_date, datetime.time(9), tzinfo=zoneinfo.ZoneInfo(tournament.timezone)
    )
    return soccer_factories.MatchFactory(
        stage=stage, scheduled_start=start, duration=datetime.timedelta(minutes=25), **kwargs
    )
