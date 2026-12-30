"""A page with live scores, fed by a stand-in for the server's WebSocket."""

import datetime as dt
import json
import re
import time

import pytest
from django.urls import reverse
from django.utils import timezone
from playwright.sync_api import expect

from core.models import tournament_tz
from core.tests.factories import FieldFactory, TeamFactory
from soccer.services import live_socket
from soccer.tests.factories import MatchFactory
from soccer.tests.live_page import live
from tests.browser.conftest import assert_no_console_errors


@pytest.fixture
def feed(page, monkeypatch):
    """The server's end: ``feed.say(...)`` sends the page a message."""
    monkeypatch.setattr(live_socket, "served", True)

    class Feed:
        def __init__(self):
            self.sockets, self.ahead = [], 0

        def now(self):
            return int(time.time() * 1000) + self.ahead

        def say(self, **message):
            self.sockets[-1].send(json.dumps({"now": self.now(), **message}))

        def pass_time(self, ms):
            """Both ends' clocks jump; the page needs ``page.clock.install()``."""
            self.ahead += ms
            page.clock.fast_forward(ms)

    feed = Feed()

    def opened(ws):
        ws.on_message(lambda text: feed.sockets.append(ws))  # the pass

    page.route_web_socket(re.compile(r"/live/$"), opened)
    return feed


def _state(feed, match, **over):
    now = feed.now()
    return {
        "id": match.pk,
        "home": 2,
        "away": 1,
        "stage": "first_half",
        "ms": 65_000,
        "left": 535_000,
        "down": False,
        "running": True,
        "as_of": now,
        "seen": now,
        "final": None,
        **over,
    }


def _connected(page, feed, count=1):
    deadline = time.monotonic() + 10
    while len(feed.sockets) < count and time.monotonic() < deadline:
        page.wait_for_timeout(20)
    assert len(feed.sockets) == count


def test_a_score_goes_live_runs_goes_quiet_and_becomes_final(
    page, feed, public_tournament, league, stage
):
    """What the page's script does by itself. Slow: it reconnects, once after up to 3 s."""
    match = MatchFactory(
        stage=stage,
        field=FieldFactory(tournament=public_tournament),
        scheduled_start=timezone.now(),
    )
    page.clock.install()
    page.goto(reverse("soccer:schedule", args=[public_tournament.slug]))
    place = page.locator(f'[data-live="{match.pk}"]')
    row = page.locator("tr", has=place)
    expect(place).to_be_hidden()
    expect(row.locator(".status-pill")).to_be_visible()

    _connected(page, feed)
    feed.say(states=[_state(feed, match)], all=True)
    expect(place).to_contain_text("2\N{EN DASH}1")
    expect(place).to_contain_text("live, not final")
    expect(place.locator(".live-clock")).to_have_text(re.compile(r"^1:0[5-9]$"))
    feed.pass_time(3000)
    expect(place.locator(".live-clock")).to_have_text(re.compile(r"^1:(08|09|1\d)$"))
    expect(row.locator(".status-pill")).to_be_hidden()
    expect(page.locator("[data-live-feed]")).to_have_text("Live scores are not final")

    # The server is there, the referee's phone is not.
    feed.say()
    feed.pass_time(3000)
    expect(place.locator(".live-note")).to_have_text(re.compile(r"^last update \d seconds ago$"))
    expect(page.locator("[data-live-feed]")).to_have_text("Live scores are not final")
    feed.say(heard=[match.pk])
    expect(place.locator(".live-note")).to_be_empty()

    # Counting stops at the end of the half, however long the phone is silent.
    feed.say(states=[_state(feed, match, ms=599_000, left=1_000)])
    feed.pass_time(3000)
    expect(place.locator(".live-clock")).to_have_text("10:00")

    # A game controller's clock counts down, and stops at the end too.
    feed.say(states=[_state(feed, match, ms=0, left=5_000, down=True)])
    expect(place.locator(".live-clock")).to_have_text(re.compile(r"^0:0[1-5] left$"))
    feed.pass_time(6000)
    expect(place.locator(".live-clock")).to_have_text("0:00 left")

    feed.say(states=[_state(feed, match, final="3\N{EN DASH}1")])
    expect(place).to_have_text("3\N{EN DASH}1final")
    feed.say(gone=[match.pk])
    expect(place).to_be_hidden()
    expect(row.locator(".status-pill")).to_be_visible()

    # A dropped connection comes back by itself, with what is true by then.
    feed.say(states=[_state(feed, match)])
    expect(place).to_be_visible()
    feed.sockets[-1].close(code=1012)
    _connected(page, feed, 2)
    feed.say(states=[], all=True)
    expect(place).to_be_hidden()

    # The server ends it now and then: the page asks for a new pass and comes back.
    feed.sockets[-1].close(code=live_socket.PASS_EXPIRED["code"])
    _connected(page, feed, 3)
    feed.say(states=[_state(feed, match)], all=True)
    expect(place).to_be_visible()
    assert_no_console_errors(page)


def test_without_a_websocket_the_page_asks(page, public_tournament, league, stage):
    """Only the script fills in the score. Slow: it loads a page."""
    match = MatchFactory(
        stage=stage,
        field=FieldFactory(tournament=public_tournament),
        scheduled_start=timezone.now(),
    )
    live(match)
    page.goto(reverse("soccer:schedule", args=[public_tournament.slug]))
    expect(page.locator(f'[data-live="{match.pk}"]')).to_contain_text("2\N{EN DASH}1")
    assert_no_console_errors(page)


def test_a_long_name_makes_room_for_the_score_on_a_venue_screen(
    page, feed, public_tournament, league, stage
):
    """Whether a line fits is layout. Slow: it loads a page."""
    t = public_tournament
    long = "The Extraordinarily Long Named Robot Team From Far Away"
    match = MatchFactory(
        stage=stage,
        field=FieldFactory(tournament=t, name="Field 1"),
        scheduled_start=dt.datetime.combine(t.start_date, dt.time(10), tzinfo=tournament_tz(t)),
        home_team=TeamFactory(league=league, name=long),
        away_team=TeamFactory(league=league, name="Short"),
    )
    page.set_viewport_size({"width": 1920, "height": 1080})
    page.goto(reverse("tournament:venue_screen", args=[t.slug]) + "?leagues=IR&size=42")
    _connected(page, feed)
    height = page.locator(".venue li").first.bounding_box()["height"]
    feed.say(states=[_state(feed, match, seen=feed.now() - 60_000)], all=True)
    place = page.locator(f'[data-live="{match.pk}"]')
    expect(place.locator(".live-note")).to_have_text("last update 1 minute ago")
    row = page.locator(".venue li", has=place)
    assert row.bounding_box()["height"] == pytest.approx(height, abs=1)
    # Nothing of the score is cut off, and the names slide in the room that is left.
    assert place.evaluate("(el) => el.scrollWidth <= el.clientWidth + 1")
    names = row.locator("strong").first
    expect(names).to_have_class(re.compile("scrolls"))
    assert names.evaluate(
        "(el) => el.querySelector('.marquee').offsetWidth - el.clientWidth"
        " + parseFloat(el.style.getPropertyValue('--marquee-shift'))"
    ) == pytest.approx(0, abs=1)
    # Other teams play than planned: their names stand in the row, until the planned ones play.
    playing = _state(feed, match, seen=feed.now()) | {"teams": ["Carol", "Dave"]}
    feed.say(states=[playing])
    expect(names).to_have_text("Carol - Dave")
    expect(names).not_to_have_class(re.compile("scrolls"))
    feed.say(states=[playing | {"teams": None}])
    expect(names).to_contain_text(long)
    expect(names).to_have_class(re.compile("scrolls"))
    assert_no_console_errors(page)
