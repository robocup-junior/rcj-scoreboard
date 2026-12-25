"""Helpers shared between tests, moved out of ``test_publish_changes``."""

import datetime as dt

import pytest
from django.core.cache import cache

from core.models import NotificationSettings, ReminderRule
from core.notifications import optin as optins
from core.publish.state import CHANGED
from core.tests.factories import FieldFactory, LeagueFactory, StageFactory, TeamFactory
from soccer.models import Match, ScheduleTemplate
from soccer.publish import matches as publishing
from soccer.tests.factories import MatchFactory

UTC = dt.UTC


def at(hour, minute=0):
    return dt.datetime(2030, 3, 14, hour, minute, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _fresh_cache():
    cache.clear()


@pytest.fixture
def world(public_tournament):
    t = public_tournament
    t.timezone = "UTC"
    t.start_date, t.end_date = dt.date(2030, 3, 14), dt.date(2030, 3, 16)
    t.save()
    ScheduleTemplate.objects.get_or_create(
        tournament=t, defaults={"default_match_duration": dt.timedelta(minutes=20)}
    )
    NotificationSettings.objects.create(tournament=t, enabled=True, batch_minutes=10)
    # One reminder 30 minutes before (the old single lead time), as reminder rules.
    # The seed's match, shift and wildcard rows ("" is everything else, already 30 minutes).
    for rule in ReminderRule.objects.filter(tournament=t, category__in=["match", "shift", ""]):
        rule.reminders, rule.minimum = [{"before": 30}], []
        rule.save()
    league = LeagueFactory(tournament=t, abbrev="SO", name="Soccer")
    stage = StageFactory(league=league, name="Swiss", status="open")
    mine = TeamFactory(league=league, name="Mine")
    rival = TeamFactory(league=league, name="Rival")
    third = TeamFactory(league=league, name="Third")
    mine.contacts.create(email="mum@example.test", kind="mentor")
    optins.record_optin(t, "mum@example.test", source="host")
    t3, t5 = FieldFactory(tournament=t, name="Table 3"), FieldFactory(tournament=t, name="Table 5")

    class W:
        pass

    w = W()
    w.__dict__.update(
        t=t, league=league, stage=stage, mine=mine, rival=rival, third=third, t3=t3, t5=t5
    )

    def match(seq, **kw):
        kw.setdefault("visibility", "internal")
        kw.setdefault("scheduled_start", at(14) + dt.timedelta(hours=seq - 1))
        kw.setdefault("field", t3)
        return MatchFactory(stage=stage, sequence=seq, code=f"SO#1:{seq:02d}", **kw)

    w.match = match
    return w


def publish(w, *matches):
    return publishing.set_visibility(w.t, [m.pk for m in matches], publishing.PUBLISH)


def publish_changes(tournament):
    """Publish every changed match, as a host who selects them all on the calendar does."""
    published = Match.objects.published().filter(stage__league__tournament=tournament)
    changed = [m.pk for m in published if m.publish_state == CHANGED]
    return publishing.set_visibility(tournament, changed, publishing.PUBLISH)


def resave(match, **fields):
    """A plain save of the working values, as every staff page does it."""
    match.refresh_from_db()
    for name, value in fields.items():
        setattr(match, name, value)
    match.save()
    return match
