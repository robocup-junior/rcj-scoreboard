"""Layout of the public venue screen on a 16:9 TV and a phone."""

import datetime
from urllib.parse import parse_qs, urlsplit

from django.urls import reverse
from django.utils import timezone
from playwright.sync_api import expect

from core.models import Screen, ScreenConfig, TeamEvent, tournament_tz
from core.tests.factories import FieldFactory, LeagueFactory, TeamFactory
from tests.browser.picklist import pick
from tests.helpers import venue_screen_world


def test_long_titles_keep_every_line_and_the_qr_in_view(page, public_tournament, league):
    """A real browser measures the lines of each shape at its own viewport, and a phone."""
    t = public_tournament
    start = datetime.datetime.combine(t.start_date, datetime.time(10), tzinfo=tournament_tz(t))
    for n in range(5):
        interview = TeamEvent.objects.create(
            tournament=t,
            kind="interview",
            name=f"Group {n}: Solar Racing, Lightning Bolts, Jumping Jacks, Circuit Breakers, Atlas",
            starts_at=start,
            ends_at=start + datetime.timedelta(minutes=20),
            public=True,
            published_at=start,
        )
        interview.teams.add(TeamFactory(league=league))
        interview.fields.add(FieldFactory(tournament=t, group="room", name=f"Room {n}"))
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


def _screen(t, query):
    return reverse("tournament:venue_screen", args=[t.slug]) + query


def test_a_line_too_long_for_its_place_slides_to_its_end_before_the_page_turns(
    page, public_tournament, league
):
    """Nothing is cut off with "…": a long name slides sideways by itself until its end shows."""
    t = public_tournament
    start = datetime.datetime.combine(t.start_date, datetime.time(10), tzinfo=tournament_tz(t))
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
        interview.fields.add(
            FieldFactory(tournament=t, group="room", name=room, short_name=room[:20])
        )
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


def test_the_page_bar_fills_along_the_bottom_edge_from_where_the_page_is(
    monkeypatch, page, public_tournament, league
):
    """The fill is a CSS animation, which a view test cannot see: a TV that loads 5 s into a
    20 s page shows the bar a quarter full, growing for the 15 s left."""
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
    page.goto(reverse("tournament:saved_screen", args=[t.slug, screen.code]))
    shown, length, filled, edge = page.locator(".venue-bar").evaluate(
        """(bar) => {
            const [fill] = bar.getAnimations();
            fill.pause();
            const box = bar.getBoundingClientRect();
            return [
                fill.currentTime / 1000,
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


def test_field_names_and_league_tags_read_large_on_a_tv(page, public_tournament, stage):
    """A TV opens a shared link signed out; both chosen leagues' rows render with large labels."""
    t = public_tournament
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


def test_sidebar_chooser_refuses_nothing_ticked_and_opens_a_rotation(host_page, smoke):
    page = host_page
    smoke.tournament.is_public = True
    smoke.tournament.save(update_fields=["is_public"])
    LeagueFactory(tournament=smoke.tournament, name="Second League", abbrev="SEC")
    LeagueFactory(tournament=smoke.tournament, name="Third League", abbrev="THD")
    page.goto(f"/t/{smoke.tournament.slug}/")
    sidebar = page.get_by_role("complementary", name="Primary navigation")
    chooser = sidebar.locator("form.screen-chooser")

    chooser.get_by_role("button", name="Open").click()
    expect(chooser.get_by_role("alert")).to_have_text("Tick at least one league.")
    assert len(page.context.pages) == 1

    leagues = chooser.locator("#side-displays")
    pick(leagues, "Smoke League (SMK)")
    pick(leagues, "Second League (SEC)")
    page.keyboard.press("Escape")
    with page.expect_popup() as launched:
        chooser.get_by_role("button", name="Open").click()
    screen = launched.value
    try:
        screen.wait_for_load_state()
        query = parse_qs(urlsplit(screen.url).query)
        assert query["leagues"] == ["SMK", "SEC"] and query["mode"] == ["rotate"]
        # The folded options go along at their defaults; a ticked box's "1" follows its "0".
        assert query["now"] == ["0", "1"] and query["every"] == ["15"]
    finally:
        screen.close()


def test_long_team_names_fit_both_door_slots_after_rotation(page, public_tournament, league):
    """Measure the resized text after rotating the same TV from landscape to portrait."""
    t = public_tournament
    room = FieldFactory(tournament=t, group="room")
    now = timezone.now()
    for minutes in (-10, 10):
        start = now + datetime.timedelta(minutes=minutes)
        talk = TeamEvent.objects.create(
            tournament=t,
            kind="interview",
            name="Robot design",
            starts_at=start,
            ends_at=start + datetime.timedelta(minutes=20),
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
