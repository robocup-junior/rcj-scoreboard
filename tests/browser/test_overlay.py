"""The livestream overlay as OBS shows it: see-through, and following its field by itself."""

import datetime as dt
import re

import pytest
from django.urls import reverse
from django.utils import timezone
from playwright.sync_api import expect

from core.tests.factories import FieldFactory, TeamFactory
from soccer.tests.factories import MatchFactory, report_match
from soccer.tests.live_page import live
from tests.browser.conftest import assert_no_console_errors
from tests.browser.live_feed import connected, state

LONG = "The Extraordinarily Long Named Robot Team From Far Away"
AN_ASK = 10_000  # static/js/overlay.js, EVERY


@pytest.fixture
def field(public_tournament):
    return FieldFactory(tournament=public_tournament, name="Field 1")


def _open(page, field):
    page.set_viewport_size({"width": 1920, "height": 1080})
    page.goto(reverse("soccer:field_overlay", args=[field.tournament.slug, field.pk]))


def test_it_follows_its_field_without_a_reload(page, feed, league, stage, field):
    """What the page's scripts do by themselves, and its layout. Slow: it asks for the page three
    times."""
    page.clock.install()
    _open(page, field)
    page.evaluate("window.sameDocument = true")
    expect(page.locator("[data-live-feed]")).to_be_hidden()
    assert not feed.sockets  # nothing to follow yet

    now = timezone.now()
    visitors = TeamFactory(league=league, name="Unbroken" * 14)
    first, second = (
        MatchFactory(
            stage=stage,
            field=field,
            scheduled_start=now + minutes * dt.timedelta(minutes=1),
            duration=dt.timedelta(minutes=25),
            home_team=TeamFactory(league=league, name=name),
            away_team=visitors,
        )
        for name, minutes in (("Early Birds", -20), (LONG, -1))
    )
    live(first)
    feed.pass_time(AN_ASK)
    home = page.locator(".overlay-team").first
    expect(home).to_have_text("Early Birds")
    connected(page, feed)
    feed.say(
        states=[state(feed, first), state(feed, second, home=0, away=0, ms=0, running=False)],
        all=True,
    )
    score = page.locator(".overlay-score")
    expect(score.locator(".live-score")).to_have_text("2\N{EN DASH}1")
    expect(score.locator(".live-clock")).to_have_text(re.compile(r"^1:0\d$"))
    expect(score.locator(".overlay-vs")).to_be_hidden()
    expect(page.locator("[data-live-feed]")).to_have_text("Live scores are not final")
    note = score.locator(".live-note")
    expect(note).to_be_hidden()

    # overlay.css leaves out words that other pages show, but not how old the score is.
    feed.pass_time(3000)
    feed.say()
    feed.pass_time(3000)
    expect(note).to_be_visible()

    # Another team plays than planned (the game controller says so), and then the planned one.
    feed.say(states=[state(feed, first, teams=["Carol", "Dave"])])
    expect(page.locator(".overlay-team")).to_have_text(["Carol", "Dave"])
    expect(score.locator(".live-score")).to_have_text("2\N{EN DASH}1")
    feed.say(states=[state(feed, first)])
    expect(home).to_have_text("Early Birds")

    # The next match takes over, with the score this page heard before it was on.
    report_match(first, 2, 1)
    feed.pass_time(AN_ASK)
    expect(home).to_have_text(LONG)
    expect(score.locator(".live-score")).to_have_text("0\N{EN DASH}0")
    assert page.evaluate("window.sameDocument")

    # Only the plates cover the video, and the long names fit.
    assert page.evaluate(
        "[document.documentElement, document.body, document.getElementById('overlay-match')]"
        ".every((el) => getComputedStyle(el).backgroundColor === 'rgba(0, 0, 0, 0)')"
    )
    plate = page.locator(".overlay-plate").bounding_box()
    assert plate["x"] >= 0 and plate["x"] + plate["width"] <= 1920
    assert plate["height"] < 200 and plate["y"] + plate["height"] < 1080
    for name in page.locator(".overlay-team").all():
        box = name.bounding_box()
        assert box["x"] >= plate["x"] and box["x"] + box["width"] <= plate["x"] + plate["width"]
        assert name.evaluate("(el) => el.scrollWidth <= el.clientWidth + 1")

    report_match(second, 1, 0)
    feed.pass_time(AN_ASK)
    # Its result and the next match stand there now; nothing in them is live.
    expect(page.locator(".overlay-plate[data-live-row]")).to_have_count(0)
    expect(page.locator("[data-live-feed]")).to_be_hidden()
    assert_no_console_errors(page)
