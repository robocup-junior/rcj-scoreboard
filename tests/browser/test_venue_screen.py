"""Layout of the public venue screen on a 16:9 TV and a phone."""

import datetime
from urllib.parse import parse_qs, urlsplit

from django.urls import reverse
from playwright.sync_api import expect

from core.models import TeamEvent, tournament_tz
from core.tests.factories import FieldFactory, LeagueFactory
from tests.browser.picklist import pick
from tests.helpers import venue_screen_world


def test_group_interviews_leave_the_schedule_qr_in_view(page, public_tournament):
    """A real browser measures wrapping of long group titles at the two viewport sizes."""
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
        interview.fields.add(FieldFactory(tournament=t, group="room", name=f"Room {n}"))
    page.set_viewport_size({"width": 1280, "height": 720})
    page.goto(reverse("tournament:venue_screen", args=[t.slug]))
    page.locator("ol li").first.wait_for()
    qr = page.locator("footer svg").bounding_box()
    assert qr["y"] + qr["height"] <= 720
    page.set_viewport_size({"width": 375, "height": 812})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def _screen(t, query):
    return reverse("tournament:venue_screen", args=[t.slug]) + query


def test_field_names_and_league_tags_read_large_on_a_tv(page, public_tournament, stage):
    """A TV opens a shared link signed out; both chosen leagues' rows render with large labels."""
    t = public_tournament
    venue_screen_world(t, stage)
    page.set_viewport_size({"width": 1920, "height": 1080})
    page.goto(_screen(t, "?leagues=IR,RL&mode=combined"))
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
        assert query == {"leagues": ["SMK", "SEC"], "mode": ["rotate"]}
    finally:
        screen.close()
