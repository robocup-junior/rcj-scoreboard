"""The daily time window on tournaments and leagues: rules, inheritance and the forms."""

import datetime

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from core.models import TimeWindow
from core.tests.factories import LeagueFactory, TournamentFactory

pytestmark = pytest.mark.django_db

NINE = datetime.time(9)
FIVE_PM = datetime.time(17)
# The league form requires a soccer league's scoring fields.
SOCCER_SCORING = {"points_win": 3, "points_draw": 1, "points_loss": 0, "bye_home_goals": 10}


def test_the_window_rules_hold_in_python_and_in_the_database():
    """A tournament and a league alike: both or neither time, the start before the end; the
    league inherits the tournament's window unless it has its own."""
    for factory in (TournamentFactory, LeagueFactory):
        obj = factory(day_starts_at=None, day_ends_at=None)
        for starts_at, ends_at, field in [
            (NINE, None, "day_ends_at"),
            (None, FIVE_PM, "day_starts_at"),
            (FIVE_PM, NINE, "day_ends_at"),
            (NINE, NINE, "day_ends_at"),
        ]:
            obj.day_starts_at, obj.day_ends_at = starts_at, ends_at
            with pytest.raises(ValidationError) as exc:
                obj.full_clean()
            assert field in exc.value.message_dict, (factory, starts_at, ends_at)
            with transaction.atomic(), pytest.raises(IntegrityError):
                type(obj).objects.filter(pk=obj.pk).update(
                    day_starts_at=starts_at, day_ends_at=ends_at
                )
        for starts_at, ends_at in [(None, None), (NINE, FIVE_PM)]:
            obj.day_starts_at, obj.day_ends_at = starts_at, ends_at
            obj.full_clean()

    assert TournamentFactory().time_window() is None
    window = TournamentFactory(day_starts_at=NINE, day_ends_at=FIVE_PM).time_window()
    assert window == TimeWindow(NINE, FIVE_PM)
    assert str(window) == "09:00-17:00"

    tournament = TournamentFactory()
    league = LeagueFactory(tournament=tournament)
    assert league.time_window() is None
    tournament.day_starts_at, tournament.day_ends_at = NINE, FIVE_PM
    tournament.save()
    league.refresh_from_db()
    assert league.time_window() == TimeWindow(NINE, FIVE_PM)
    league.day_starts_at, league.day_ends_at = datetime.time(8, 30), datetime.time(12)
    assert league.time_window() == TimeWindow(datetime.time(8, 30), datetime.time(12))
