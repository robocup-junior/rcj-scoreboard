"""The to-do about a TV that went dead (``core.calendar.screen_todo``)."""

from datetime import datetime, time, timedelta

import pytest
from auditlog.models import LogEntry
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from core.models import ReminderRule, Screen, ScreenConfig, TodoDismissal, tournament_tz
from core.scopes import staff_snapshot
from core.setup.todo import State, Urgency, tournament_todo, visible_items
from core.tests.factories import FieldFactory, LeagueFactory
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db


@pytest.fixture
def hall(public_tournament, league):
    """A TV of a tournament open from 9 to 18."""
    t = public_tournament
    t.day_starts_at, t.day_ends_at = time(9), time(18)
    t.save()
    FieldFactory(tournament=t)
    return Screen.objects.create(tournament=t, name="Hall A")


@pytest.fixture
def at(monkeypatch, tournament):
    """``at(10, 5)``: the clock says 10:05 of the first day (``day=1``: of the second)."""

    def freeze(hour, minute=0, second=0, day=0):
        date = tournament.start_date + timedelta(days=day)
        now = datetime.combine(date, time(hour, minute, second), tzinfo=tournament_tz(tournament))
        monkeypatch.setattr(timezone, "now", lambda: now)
        return now

    return freeze


def _load(screen, client=None):
    """The TV's own reload of its page."""
    url = reverse("tournament:saved_screen", args=[screen.tournament.slug, screen.code])
    assert (client or Client()).get(url, {"tv": "1"}).status_code == 200


def _dead(tournament, user):
    grouped = tournament_todo(tournament, staff=staff_snapshot(user, tournament), user=user)
    items = [i for items in grouped.values() for i in items]
    return [
        i for i in visible_items(items, staff_snapshot(user, tournament)) if i.step == "dead_screen"
    ]


def test_a_silent_tv_is_a_todo_until_it_loads_again(at, hall, host):
    t = hall.tournament
    Screen.objects.create(tournament=t, name="Never on")
    at(10)
    _load(hall)
    at(10, 3)
    assert _dead(t, host) == []
    now = at(10, 12)
    [item] = _dead(t, host)
    assert item.title == "Check the TV Hall A" and "12 min ago" in item.hint
    assert item.url == reverse("tournament:screens", args=[t.slug]) + f"#screen-{hall.code}"
    assert item.urgency(now) == Urgency.OVERDUE and item.actionable_by(staff_snapshot(host, t))
    _load(hall)
    assert _dead(t, host) == []


def test_no_todo_outside_the_hours_or_for_a_tv_that_was_not_on_today(at, hall, host):
    t = hall.tournament
    at(17, 50)
    _load(hall)
    at(17, 55)
    assert len(_dead(t, host)) == 1
    at(18)
    assert _dead(t, host) == []  # the halls are closed
    at(10, day=1)
    assert _dead(t, host) == []  # not on yet today
    # Loaded while the halls were closed, on a day after the tournament.
    at(10, day=5)
    _load(hall)
    at(10, 30, day=5)
    assert _dead(t, host) == []
    # A tournament that says no hours has no time at which a TV must be on.
    t.day_starts_at = t.day_ends_at = None
    t.save()
    at(10)
    Screen.objects.filter(pk=hall.pk).update(last_seen_at=timezone.now() - timedelta(minutes=30))
    assert _dead(t, host) == []


def test_the_tournament_says_how_long_a_tv_may_be_silent(at, hall, host):
    rule = ReminderRule.objects.create(
        tournament=hall.tournament, category="todo.dead_screen", reminders=[{"after_s": 1200}]
    )
    at(10)
    _load(hall)
    at(10, 12)
    assert _dead(hall.tournament, host) == []
    at(10, 21)
    assert len(_dead(hall.tournament, host)) == 1
    rule.reminders = []  # off
    rule.save()
    assert _dead(hall.tournament, host) == []


def test_no_todo_while_the_tournament_is_private(at, hall, host):
    at(10)
    _load(hall)
    at(10, 30)
    hall.tournament.is_public = False
    assert _dead(hall.tournament, host) == []


def test_only_the_tv_itself_counts_as_seen(at, hall, host, league):
    display = ScreenConfig.objects.create(tournament=hall.tournament, name="Hall")
    display.leagues.add(league)
    hall.configs.add(display)
    at(10)
    client = Client()
    client.force_login(host)
    page = client.get(reverse("tournament:screens", args=[hall.tournament.slug]))
    assert "Last seen" not in page.content.decode()
    [row] = page.context["screens"]
    # Open, with its reload, and a link tried once with a click on its page counter.
    opened = client.get(row.open_url)
    assert client.get(opened.context["next_url"]).status_code == 200
    first = client.get(row.link)
    assert client.get(first.context["turn_url"]).status_code == 200
    hall.refresh_from_db()
    assert hall.last_seen_at is None
    # The page at the link reloads itself: a TV, even one signed in as the host.
    assert client.get(first.context["next_url"]).status_code == 200
    hall.refresh_from_db()
    assert hall.last_seen_at == timezone.now()
    page = client.get(reverse("tournament:screens", args=[hall.tournament.slug]))
    assert "Last seen" in page.content.decode()


def test_a_tv_is_written_down_at_most_every_30_seconds(at, hall):
    logged = LogEntry.objects.count()

    def writes():
        with CaptureQueriesContext(connection) as queries:
            _load(hall)
        assert sum("UPDATE" in q["sql"] for q in queries) == 1
        hall.refresh_from_db()
        return hall.last_seen_at

    first = at(10)
    assert writes() == first
    at(10, 0, 29)
    assert writes() == first
    later = at(10, 0, 31)
    assert writes() == later
    assert LogEntry.objects.count() == logged  # a TV that is on is no news


def test_only_who_manages_the_tv_sees_the_todo(at, hall, host):
    t = hall.tournament
    rescue = LeagueFactory(tournament=t, league_type="rescue", abbrev="RL", name="Rescue Line")
    config = ScreenConfig.objects.create(tournament=t, name="Rescue")
    config.leagues.add(rescue)
    hall.configs.add(config)
    at(10)
    _load(hall)
    at(10, 30)
    assert len(_dead(t, host)) == 1
    assert len(_dead(t, make_caller("rescue.committee", t))) == 1
    assert _dead(t, make_caller("soccer.committee", t)) == []  # shows a league not theirs
    assert _dead(t, make_caller("rescue.judge", t)) == []


def test_a_dismissed_outage_is_the_viewers_own_and_the_next_one_shows_again(at, hall, host):
    t = hall.tournament
    other = make_caller("soccer.committee", t)
    at(10)
    _load(hall)
    at(10, 30)
    client = Client()
    client.force_login(other)
    [item] = _dead(t, other)
    url = reverse("tournament:todo_dismiss", args=[t.slug])
    assert client.post(url, {"key": item.key}).status_code == 302
    assert TodoDismissal.objects.count() == 1
    assert [i.state for i in _dead(t, other)] == [State.DISMISSED]
    assert [i.state for i in _dead(t, host)] == [State.OPEN]
    _load(hall)
    at(11)
    assert [i.state for i in _dead(t, other)] == [State.OPEN]
