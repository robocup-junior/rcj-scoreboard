"""Layout of the public venue screen on a 16:9 TV and a phone."""

import datetime
from urllib.parse import parse_qs, urlsplit

from django.urls import reverse
from playwright.sync_api import expect

from core.models import TeamEvent, tournament_tz
from core.tests.factories import FieldFactory, LeagueFactory
from core.tests.test_venue_screen import _two_leagues
from tests.browser.picklist import pick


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


def test_a_shared_link_reopens_the_same_display_signed_out(page, public_tournament, stage):
    """The link alone picks the leagues and the mode: a TV nobody clicks on shows the same."""
    t = public_tournament
    _two_leagues(t, stage)
    page.goto(_screen(t, "?leagues=IR,RL&mode=combined"))
    expect(page.locator("h1")).to_contain_text("IR, RL")
    expect(page.locator(".venue-label")).to_have_text(["IR", "RL"])
    expect(page.locator(".venue-dots")).to_contain_text("Panel 1 of 2")
    page.goto(_screen(t, "?leagues=IR,RL&mode=rotate"))
    expect(page.locator(".panel-head h2")).to_have_text("Schedule · Infrared")
    expect(page.locator(".venue-label")).to_have_text(["IR"])


def test_field_names_and_league_tags_read_large_on_a_tv(page, public_tournament, stage):
    t = public_tournament
    _two_leagues(t, stage)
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
    sections = sidebar.locator(".side-section").all_text_contents()
    assert sections.index("Displays") < sections.index("Leagues")
    chooser = sidebar.locator("form.screen-chooser")
    expect(chooser.locator("#side-displays [data-pl-row] label")).to_have_text(
        ["Smoke League (SMK)", "Second League (SEC)", "Third League (THD)"]
    )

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
        expect(screen.locator("h1")).to_contain_text("SMK, SEC")
    finally:
        screen.close()


def test_public_page_chooser_opens_one_combined_list(page, live_server, smoke):
    smoke.tournament.is_public = True
    smoke.tournament.save(update_fields=["is_public"])
    LeagueFactory(tournament=smoke.tournament, name="Second League", abbrev="SEC")
    page.goto(f"/t/{smoke.tournament.slug}/")
    card = page.locator(".panel").filter(has=page.get_by_text("Displays", exact=True))
    chooser = card.locator("form.screen-chooser")
    pick(chooser.locator("#dash-displays"), "Second League (SEC)")
    page.keyboard.press("Escape")
    pick(chooser.locator("#dash-displays-mode"), "One combined list")
    with page.expect_popup() as launched:
        chooser.get_by_role("button", name="Open").click()
    screen = launched.value
    try:
        screen.wait_for_load_state()
        query = parse_qs(urlsplit(screen.url).query)
        assert query == {"leagues": ["SEC"], "mode": ["combined"]}
        expect(screen.locator("h1")).to_contain_text("Second League")
    finally:
        screen.close()
