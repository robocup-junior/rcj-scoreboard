"""Layout of the public venue screen on a 16:9 TV and a phone."""

import datetime

from django.urls import reverse
from django.utils import timezone
from playwright.sync_api import expect

from core.models import Screen, ScreenConfig, TeamEvent, tournament_tz
from core.tests.factories import FieldFactory, TeamFactory
from tests.helpers import venue_screen_world


def _screen(t, query):
    return reverse("tournament:venue_screen", args=[t.slug]) + query


def _interview(t, league, name, room, start, **field):
    interview = TeamEvent.objects.create(
        tournament=t,
        kind="interview",
        name=name,
        starts_at=start,
        ends_at=start + datetime.timedelta(minutes=20),
        public=True,
        published_at=start,
    )
    interview.teams.add(TeamFactory(league=league))
    interview.fields.add(FieldFactory(tournament=t, group="room", name=room, **field))


def test_long_lines_slide_keep_every_row_and_the_qr_in_view_and_door_names_fit(
    page, public_tournament, league, stage
):
    """A real browser measures the lines of each shape at its own viewport, a phone, and the door
    slots after a rotation. One tournament serves the three screens."""
    t = public_tournament
    start = datetime.datetime.combine(t.start_date, datetime.time(10), tzinfo=tournament_tz(t))

    # A line too long for its place slides to its end before the page turns: nothing is cut off
    # with "…", a long name slides sideways by itself until its end shows.
    for name, room in (
        (
            "Solar Racing, Lightning Bolts, Jumping Jacks, Circuit Breakers and Atlas Robotics",
            "Room 1",
        ),
        (
            "Solar Racing",
            "Main hall, north wing, the corner behind the big stage, by Robot Inspection",
        ),
    ):
        _interview(t, league, name, room, start, short_name=room[:20])
    page.set_viewport_size({"width": 1920, "height": 1080})
    # The shortest page time: the end has to show within it, however long the line.
    page.goto(_screen(t, "?leagues=IR&size=42&every=10"))
    for end in ("Atlas Robotics", "by Robot Inspection"):
        line = page.locator(".venue li > .scrolls", has_text=end).first
        expect(line).to_be_visible()
        assert line.evaluate("(el) => getComputedStyle(el).textOverflow") == "clip"
        # Stop the slide where its end shows (90%): the right-aligned room too starts at its
        # first letter and ends at its last, and the page has not turned yet.
        shown_at, first_letter, past_right = line.evaluate(
            """(el) => {
                const text = el.querySelector(':scope > .marquee');
                const [slide] = text.getAnimations();
                slide.pause();
                slide.currentTime = 0;
                const first = text.getBoundingClientRect().left - el.getBoundingClientRect().left;
                slide.currentTime = slide.effect.getComputedTiming().duration * 0.9;
                const t = text.getBoundingClientRect(), box = el.getBoundingClientRect();
                return [slide.currentTime / 1000, first, t.right - box.right];
            }"""
        )
        assert shown_at <= 10, end
        assert abs(first_letter) <= 1 and past_right <= 1, end
    # A line that fits keeps still.
    assert page.locator(".venue li > .scrolls", has_text="Room 1").count() == 0

    # Long titles keep every line and the QR in view at three shapes of TV.
    for n in range(5):
        _interview(
            t,
            league,
            f"Group {n}: Solar Racing, Lightning Bolts, Jumping Jacks, Circuit Breakers, Atlas",
            f"Annex {n}",
            start,
        )
    for query, width, height in (
        ("?leagues=IR", 1280, 720),
        ("?leagues=IR&size=15", 1920, 1080),
        ("?leagues=IR&size=27&orient=portrait", 1080, 1920),
    ):
        page.set_viewport_size({"width": width, "height": height})
        page.goto(_screen(t, query))
        page.locator("ol li").first.wait_for()
        qr = page.locator("footer svg").bounding_box()
        assert qr["y"] + qr["height"] <= height, query
        # Each row is one line of the page: a long text slides along it, never wraps out of it.
        assert page.evaluate(
            "[...document.querySelectorAll('.venue li > *')]"
            ".every((el) => el.scrollHeight <= el.parentElement.clientHeight + 1)"
        ), query
        page_box = page.locator(".venue-page").bounding_box()
        assert page_box["y"] + page_box["height"] <= qr["y"], query
    page.set_viewport_size({"width": 375, "height": 812})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")

    # Long team names fit both door slots after rotating the same TV from landscape to portrait.
    room = FieldFactory(tournament=t, group="room")
    now = timezone.now()
    for minutes in (-10, 10):
        door_start = now + datetime.timedelta(minutes=minutes)
        talk = TeamEvent.objects.create(
            tournament=t,
            kind="interview",
            name="Robot design",
            starts_at=door_start,
            ends_at=door_start + datetime.timedelta(minutes=20),
            public=True,
            published_at=now,
        )
        name = f"RoboCup Junior International Robotics Club of the Northern Lights {minutes}"
        talk.teams.add(TeamFactory(league=league, name=name))
        talk.fields.add(room)

    page.goto(_screen(t, f"?room={room.pk}"))
    for width, height in ((1280, 720), (720, 1280)):
        page.set_viewport_size({"width": width, "height": height})
        page.wait_for_function(
            """() => {
                const slots = document.querySelectorAll(".door-slot");
                return slots.length === 2 && [...slots].every(slot =>
                    slot.querySelector("strong") && slot.scrollHeight <= slot.clientHeight + 1
                    && slot.getBoundingClientRect().bottom <= innerHeight);
            }"""
        )

    # A TV opens a shared link signed out; both chosen leagues' rows render with large labels.
    venue_screen_world(t, stage)
    page.set_viewport_size({"width": 1920, "height": 1080})
    page.goto(_screen(t, "?leagues=IR,RL&mode=combined&show=next"))
    page.locator("ol li").first.wait_for()
    ratios = page.evaluate(
        """() => {
            const px = (el) => parseFloat(getComputedStyle(el).fontSize);
            const base = px(document.querySelector('.venue li'));
            return [...document.querySelectorAll('.venue-label, .venue-place')].map((el) => px(el) / base);
        }"""
    )
    assert len(ratios) == 4
    assert round(min(ratios), 3) >= 1.1


def test_the_page_bar_fills_along_the_bottom_edge_from_where_the_page_is(
    monkeypatch, page, public_tournament, league
):
    """The fill is a CSS animation, which a view test cannot see: a TV that loads 5 s into a
    20 s page shows the bar a quarter full, growing for the 15 s left. Nor can a view test
    follow the page's own reload, which is what counts the browser as the TV. Slow: it waits a
    second for that reload."""
    t = public_tournament
    screen = Screen.objects.create(tournament=t, name="Hall")
    for name, seconds in (("First", 10), ("Second", 20)):
        config = ScreenConfig.objects.create(tournament=t, name=name, seconds=seconds)
        config.leagues.set([league])
        screen.configs.add(config)
    # Second 15 of the 30 s cycle from midnight: 5 s into the second configuration's page.
    moment = datetime.datetime.combine(
        t.start_date, datetime.time(0, 0, 15), tzinfo=tournament_tz(t)
    )
    monkeypatch.setattr(timezone, "now", lambda: moment)
    page.set_viewport_size({"width": 1920, "height": 1080})
    link = reverse("tournament:saved_screen", args=[t.slug, screen.code])
    page.goto(link)
    shown, length, filled, edge = page.locator(".venue-bar").evaluate(
        """(bar) => {
            const [fill] = bar.getAnimations();
            fill.pause();
            const box = bar.getBoundingClientRect();
            // currentTime counts from the page load; the negative delay is the time already gone.
            return [
                (fill.currentTime - fill.effect.getTiming().delay) / 1000,
                fill.effect.getComputedTiming().duration / 1000,
                box.width / bar.offsetWidth,
                [box.left, box.bottom, document.documentElement.clientHeight],
            ];
        }"""
    )
    assert length == 20
    # 5 s gone when the page loaded, plus however long the browser took to get here.
    assert 5 <= shown < 8
    assert abs(filled - shown / length) < 0.01
    left, bottom, height = edge
    assert left == 0 and bottom == height

    # The first load does not count as the TV. The page then reloads itself onto ?tv=1, here
    # one second before the page ends, and that address writes the TV down as seen.
    screen.refresh_from_db()
    assert screen.last_seen_at is None
    moment += datetime.timedelta(seconds=14)
    page.goto(link)
    page.wait_for_url(f"**{link}?tv=1")
    screen.refresh_from_db()
    assert screen.last_seen_at == moment
