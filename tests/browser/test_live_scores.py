"""A page with live scores, fed by a stand-in for the server's WebSocket."""

import datetime as dt
import re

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
from tests.browser.live_feed import STREAMS, connected, state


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

    connected(page, feed)
    feed.say(states=[state(feed, match)], all=True)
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
    feed.say(states=[state(feed, match, ms=599_000, left=1_000)])
    feed.pass_time(3000)
    expect(place.locator(".live-clock")).to_have_text("10:00")

    # A game controller's clock counts down, and stops at the end too.
    feed.say(states=[state(feed, match, ms=0, left=5_000, down=True)])
    expect(place.locator(".live-clock")).to_have_text(re.compile(r"^0:0[1-5] left$"))
    feed.pass_time(6000)
    expect(place.locator(".live-clock")).to_have_text("0:00 left")

    feed.say(states=[state(feed, match, final="3\N{EN DASH}1")])
    expect(place).to_have_text("3\N{EN DASH}1final")
    feed.say(gone=[match.pk])
    expect(place).to_be_hidden()
    expect(row.locator(".status-pill")).to_be_visible()

    # A dropped connection comes back by itself, with what is true by then.
    feed.say(states=[state(feed, match)])
    expect(place).to_be_visible()
    feed.sockets[-1].close(code=1012)
    connected(page, feed, 2)
    feed.say(states=[], all=True)
    expect(place).to_be_hidden()

    # The server ends it now and then: the page asks for a new pass and comes back.
    feed.sockets[-1].close(code=live_socket.PASS_EXPIRED["code"])
    connected(page, feed, 3)
    feed.say(states=[state(feed, match)], all=True)
    expect(place).to_be_visible()
    assert_no_console_errors(page)


HIDE = """(hidden) => {
  Object.defineProperty(document, "hidden", { value: hidden, configurable: true });
  document.dispatchEvent(new Event("visibilitychange"));
}"""


@pytest.mark.console_errors_ok("the server fails for a while, on purpose")
def test_the_page_takes_the_next_way_when_one_is_blocked(page, feed, public_tournament, stage):
    """A WebSocket, else a stream, else a question every 3 s. Slow: it loads the page three times."""
    match = MatchFactory(stage=stage, scheduled_start=timezone.now())
    url = reverse("soccer:schedule", args=[public_tournament.slug])
    score = page.locator(f'[data-live="{match.pk}"] .live-score')
    feed.block_sockets()
    page.clock.install()
    page.goto(url)
    page.wait_for_function("window.streams.length === 1")
    feed.stream(states=[state(feed, match)], all=True)
    expect(score).to_have_text("2\N{EN DASH}1")
    asked = feed.asked
    feed.pass_time(4000)
    feed.stream()
    assert (feed.tries(), feed.asked) == (1, asked)

    # The next page of this tab knows it. Its stream brings nothing: a proxy keeps it back.
    feed.states = [state(feed, match, home=3)]
    page.goto(url)
    page.wait_for_function("window.streams.length === 1")
    feed.pass_time(1000)
    expect(score).to_have_text("3\N{EN DASH}1")  # it asked meanwhile
    feed.pass_time(7000)
    page.wait_for_function("!window.streams[0].open")
    feed.states = [state(feed, match, home=4)]
    feed.pass_time(3500)
    expect(score).to_have_text("4\N{EN DASH}1")
    page.wait_for_function("sessionStorage.getItem('live-way')?.startsWith('[2,')")

    # From here on it only asks, and only while somebody sees it.
    page.goto(url)
    expect(score).to_have_text("4\N{EN DASH}1")
    assert (feed.tries(), feed.streams()) == (1, [])
    page.evaluate(HIDE, True)
    asked = feed.asked
    feed.pass_time(20_000)
    page.wait_for_timeout(200)
    assert feed.asked == asked
    feed.states = [state(feed, match, home=5)]
    page.evaluate(HIDE, False)
    expect(score).to_have_text("5\N{EN DASH}1")

    # After an outage the visitor may be in another network: it begins with the WebSocket again.
    feed.down = True
    feed.pass_time(3500)
    page.wait_for_timeout(200)
    feed.down = False
    for _ in range(5):
        feed.pass_time(6000)
        page.wait_for_timeout(100)
    assert feed.tries() > 1 and feed.streams()


def test_a_stream_is_given_up_when_hidden_or_kept_back(page, feed, public_tournament, stage):
    """Slow: it loads a page."""
    match = MatchFactory(stage=stage, scheduled_start=timezone.now())
    score = page.locator(f'[data-live="{match.pk}"] .live-score')
    feed.block_sockets()
    page.clock.install()
    page.goto(reverse("soccer:schedule", args=[public_tournament.slug]))
    page.wait_for_function("window.streams.length === 1")
    feed.stream(states=[state(feed, match)], all=True)
    expect(score).to_have_text("2\N{EN DASH}1")
    page.evaluate(HIDE, True)
    assert feed.streams() == [False]
    page.evaluate(HIDE, False)
    assert feed.streams() == [False, True]
    feed.stream(states=[state(feed, match, home=3)], all=True)
    expect(score).to_have_text("3\N{EN DASH}1")

    # A proxy that sends the events on in bursts.
    feed.states = [state(feed, match, home=4)]
    feed.stream(late=5000, states=[state(feed, match, home=9)])
    assert feed.streams() == [False, False]
    feed.pass_time(3500)
    expect(score).to_have_text("4\N{EN DASH}1")
    assert_no_console_errors(page)


def test_an_interrupted_websocket_gets_another_chance(page, feed, public_tournament, stage):
    """Slow: it loads a page."""
    match = MatchFactory(stage=stage, scheduled_start=timezone.now())
    page.add_init_script(STREAMS)
    page.clock.install()
    page.goto(reverse("soccer:schedule", args=[public_tournament.slug]))
    connected(page, feed)
    feed.say(states=[state(feed, match)], all=True)
    score = page.locator(f'[data-live="{match.pk}"] .live-score')
    expect(score).to_have_text("2\N{EN DASH}1")
    # It drops, and the next one is silent: the stream takes over.
    feed.sockets[-1].close(code=1012)
    connected(page, feed, 2)
    feed.pass_time(7500)
    page.wait_for_function("window.streams.length === 1")
    feed.stream(states=[state(feed, match)], all=True)
    feed.pass_time(6000)
    feed.stream()
    feed.pass_time(6000)
    assert feed.streams() == [True]
    for _ in range(12):  # within a minute
        if len(feed.sockets) > 2:
            break
        feed.stream()
        feed.pass_time(5000)
        page.wait_for_timeout(100)
    feed.say(states=[state(feed, match, home=3)], all=True)
    expect(score).to_have_text("3\N{EN DASH}1")
    assert feed.streams() == [False]
    assert_no_console_errors(page)


def test_without_the_entry_point_the_page_asks_django(page, public_tournament, league, stage):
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
    connected(page, feed)
    height = page.locator(".venue li").first.bounding_box()["height"]
    feed.say(states=[state(feed, match, seen=feed.now() - 60_000)], all=True)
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
    playing = state(feed, match, seen=feed.now()) | {"teams": ["Carol", "Dave"]}
    feed.say(states=[playing])
    expect(names).to_have_text("Carol - Dave")
    expect(names).not_to_have_class(re.compile("scrolls"))
    feed.say(states=[playing | {"teams": None}])
    expect(names).to_contain_text(long)
    expect(names).to_have_class(re.compile("scrolls"))
    assert_no_console_errors(page)
