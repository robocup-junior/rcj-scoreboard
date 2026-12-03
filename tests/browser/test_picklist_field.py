"""The closed pick list (core.web.widgets.PickList, static/js/picklist.js) in a real browser: a
field that shows the pick and opens the list; single closes on pick; no Apply; search from 5
rows; and without JavaScript the plain list still posts."""

import re

from django.conf import settings
from django.test import Client
from playwright.sync_api import expect

from core.web.widgets import PickList

STATIC = settings.BASE_DIR / "static"
ZONES = [(z, z) for z in ("Africa/Cairo", "America/Lima", "Asia/Tokyo", "Europe/Berlin", "UTC")]
LEAGUES = [(1, "Soccer Entry (SE)"), (2, "Soccer Lightweight (SL)"), (3, "Rescue Line (RL)")]


def _mount(page, form):
    """The widget markup in a bare page with the shipped CSS and script; submits are recorded."""
    page.set_content(f"<!doctype html><html><body>{form}<p>Outside</p></body></html>")
    page.add_style_tag(path=STATIC / "vendor" / "bootstrap" / "bootstrap.min.css")
    page.add_style_tag(path=STATIC / "css" / "rcj-components.css")
    page.evaluate(
        "window.submits = []; document.addEventListener('submit', (e) => { e.preventDefault();"
        " window.submits.push(new URLSearchParams(new FormData(e.target)).toString()); });"
    )
    page.add_script_tag(path=STATIC / "js" / "picklist.js")


def test_a_single_field_shows_its_pick_and_closes_on_a_new_one(page):
    zone = PickList(choices=ZONES, single=True, label="Time zone")
    zone = zone.render("tz", "UTC", {"id": "tz"})  # an id: the rows' labels point at their inputs
    _mount(page, f'<form method="post">{zone}<button type="submit">Save</button></form>')
    field, panel = page.locator("[data-pl-pop-btn]"), page.locator("[data-pl-pop-panel]")
    expect(field).to_have_text("UTC")
    expect(field).to_have_attribute("aria-label", "Time zone: UTC")
    expect(panel).to_be_hidden()

    field.click()
    expect(field).to_have_attribute("aria-expanded", "true")
    search = page.get_by_role("searchbox")
    expect(search).to_be_focused()  # five zones: a search box
    search.fill("tok")
    page.get_by_text("Asia/Tokyo", exact=True).click()
    expect(panel).to_be_hidden()
    expect(field).to_have_text("Asia/Tokyo")
    expect(field).to_be_focused()

    # Keyboard: ArrowDown opens, the arrow keys move the pick without closing, Enter closes.
    page.keyboard.press("ArrowDown")
    expect(search).to_be_focused()
    search.fill("")
    page.keyboard.press("ArrowDown")
    expect(page.get_by_role("radio", name="Asia/Tokyo")).to_be_focused()
    page.keyboard.press("ArrowDown")
    expect(page.get_by_role("radio", name="Europe/Berlin")).to_be_checked()
    expect(panel).to_be_visible()
    page.keyboard.press("Enter")
    expect(panel).to_be_hidden()
    expect(field).to_have_text("Europe/Berlin")
    assert page.evaluate("window.submits") == []  # a POST form waits for its own Save

    field.click()
    page.keyboard.press("Escape")
    expect(panel).to_be_hidden()
    expect(field).to_be_focused()
    page.get_by_role("button", name="Save", exact=True).click()
    assert page.evaluate("window.submits") == ["tz=Europe%2FBerlin"]


def test_a_filter_ticks_apply_at_once_with_no_apply_button(page):
    leagues = PickList(choices=LEAGUES, popover="Leagues").render("league", [], {"id": "lg"})
    _mount(
        page,
        f'<form method="get" data-auto-submit>{leagues}<button type="submit">Filter</button></form>',
    )
    field, panel = page.locator("[data-pl-pop-btn]"), page.locator("[data-pl-pop-panel]")
    expect(field).to_have_text("Leagues: all")
    field.click()
    expect(page.get_by_role("searchbox")).to_have_count(0)  # three rows: no search box
    expect(page.get_by_role("checkbox", name="Soccer Entry (SE)")).to_be_focused()
    expect(page.locator("button", has_text="Apply")).to_have_count(0)

    page.get_by_label("Soccer Entry (SE)").check()
    expect(field).to_have_text("Leagues: SE")
    page.wait_for_function("window.submits.length === 1")
    assert page.evaluate("window.submits") == ["league=1"]
    expect(panel).to_be_visible()  # multi: tick freely

    page.get_by_label("Soccer Lightweight (SL)").check()
    page.get_by_label("Rescue Line (RL)").check()
    expect(field).to_have_text("Leagues: 3 selected")
    page.wait_for_function("window.submits.length === 2")  # two quick ticks: one submit
    page.get_by_text("Outside").click()
    expect(panel).to_be_hidden()
    page.wait_for_timeout(400)
    assert page.evaluate("window.submits") == ["league=1", "league=1&league=2&league=3"]


def test_select_all_ticks_the_shown_rows_and_posts_only_the_values(page):
    html = PickList(choices=ZONES, select_all=True).render("z", ["UTC"], {"id": "z"})
    _mount(page, f'<form method="post">{html}<button type="submit">Save</button></form>')
    field = page.locator("[data-pl-pop-btn]")
    expect(field).to_have_text("UTC")
    field.click()
    every = page.get_by_label("Select all")
    expect(every).to_be_visible()
    expect(every).to_have_js_property("indeterminate", True)  # one of five
    page.get_by_role("searchbox").fill("a")  # shows Africa, America and Asia, not Europe or UTC
    expect(page.locator("[data-pl-row]:visible")).to_have_count(3)
    every.check()
    expect(page.locator("[data-pl-row] input:checked")).to_have_count(4)  # and UTC from before
    expect(page.get_by_label("Europe/Berlin")).not_to_be_checked()
    page.get_by_role("searchbox").fill("")
    expect(every).to_have_js_property("indeterminate", True)
    every.check()
    expect(page.locator("[data-pl-row] input:checked")).to_have_count(5)
    expect(field).to_have_text("5 selected")
    every.uncheck()
    expect(page.locator("[data-pl-row] input:checked")).to_have_count(0)
    every.check()
    page.keyboard.press("Escape")  # the panel covers Save
    page.get_by_role("button", name="Save", exact=True).click()
    posted = page.evaluate("window.submits")[0]
    assert posted.count("z=") == 5 and "on" not in posted.split("&")[-1]  # no value for the tick


def test_the_search_box_comes_at_five_rows(page):
    four = PickList(choices=[("", "None"), *ZONES[:4]], single=True)
    four = four.render("a", "", {"id": "a"})
    five = PickList(choices=ZONES).render("b", [], {"id": "b"})
    _mount(
        page, f'<form method="post"><div id="four">{four}</div><div id="five">{five}</div></form>'
    )
    expect(page.locator("#four [data-pl-pop-btn]")).to_have_text("None")
    page.locator("#four [data-pl-pop-btn]").click()
    expect(page.locator("#four").get_by_role("searchbox")).to_have_count(0)
    page.locator("#five [data-pl-pop-btn]").focus()  # Tab out of an open panel closes it
    expect(page.locator("#four [data-pl-pop-panel]")).to_be_hidden()
    page.keyboard.press("Enter")
    expect(page.locator("#five").get_by_role("searchbox")).to_be_focused()


def test_a_plain_get_form_and_a_card_details_hold_a_closed_field_that_waits_for_its_button(page):
    """ "Add an interview" is a GET form with its own button: a pick must not navigate. A card is a
    <details>: the list in it is still closed (only the app's own drop-downs keep it open)."""
    pick = PickList(choices=ZONES, single=True, label="Template").render("t", "", {"id": "t"})
    drop = PickList(choices=LEAGUES).render("d", [], {"id": "d"})
    _mount(
        page,
        f'<details open class="panel card-block"><summary>Card</summary><form method="get">{pick}'
        f'<button type="submit">Add</button></form></details>'
        f"<details data-drop open><summary>Leagues</summary>{drop}</details>",
    )
    field = page.locator("details.card-block [data-pl-pop-btn]")
    expect(field).to_be_visible()
    field.click()
    page.get_by_text("Asia/Tokyo", exact=True).click()
    expect(field).to_have_text("Asia/Tokyo")
    page.wait_for_timeout(300)
    assert page.evaluate("window.submits") == []
    page.get_by_role("button", name="Add", exact=True).click()
    assert page.evaluate("window.submits") == ["t=Asia%2FTokyo"]
    # A drop-down of the app's own keeps its list open and has no field button.
    expect(page.locator("details[data-drop] [data-pl-pop-btn]")).to_have_count(0)
    expect(page.get_by_label("Soccer Entry (SE)")).to_be_visible()


def _signed_in(context, live_server, user):
    client = Client()
    client.force_login(user)
    context.add_cookies(
        [
            {
                "name": settings.SESSION_COOKIE_NAME,
                "value": client.cookies[settings.SESSION_COOKIE_NAME].value,
                "url": live_server.url,
            }
        ]
    )


def _zone_field(page):
    return page.locator("[data-pl-popover]").filter(has=page.locator('input[name="timezone"]'))


def test_edit_tournament_time_zone_is_a_closed_field_that_saves(host_page, smoke):
    page = host_page
    page.goto(f"/t/{smoke.tournament.slug}/edit/")
    zone = _zone_field(page)
    field = zone.locator("[data-pl-pop-btn]")
    expect(field).to_have_text("Europe/London")
    field.click()
    zone.get_by_role("searchbox").fill("Tokyo")
    zone.get_by_text("Asia/Tokyo", exact=True).click()
    expect(zone.locator("[data-pl-pop-panel]")).to_be_hidden()
    expect(field).to_have_text("Asia/Tokyo")
    page.get_by_role("button", name="Save", exact=True).click()
    page.wait_for_load_state()
    smoke.tournament.refresh_from_db()
    assert smoke.tournament.timezone == "Asia/Tokyo"


def test_without_javascript_the_time_zone_list_still_posts(browser, live_server, smoke):
    context = browser.new_context(base_url=live_server.url, java_script_enabled=False)
    try:
        _signed_in(context, live_server, smoke.host)
        page = context.new_page()
        page.goto(f"/t/{smoke.tournament.slug}/edit/")
        zone = _zone_field(page)
        expect(zone.locator("[data-pl-pop-btn]")).to_be_hidden()
        zone.locator('input[value="Asia/Tokyo"]').check()
        page.get_by_role("button", name="Save", exact=True).click()
        smoke.tournament.refresh_from_db()
        assert smoke.tournament.timezone == "Asia/Tokyo"
    finally:
        context.close()


def test_the_activity_league_filter_applies_on_tick(host_page, smoke):
    page = host_page
    page.goto(f"/t/{smoke.tournament.slug}/activity/")
    field = page.locator("#fbar-league").locator("xpath=ancestor::*[@data-pl-popover][1]")
    button = field.locator("[data-pl-pop-btn]")
    expect(button).to_have_text("Leagues: all")
    button.click()
    expect(page.locator("button", has_text="Apply")).to_have_count(0)
    field.get_by_label("Smoke League (SMK)").check()
    expect(page).to_have_url(re.compile(rf"league={smoke.league.pk}"))
    field = page.locator("#fbar-league").locator("xpath=ancestor::*[@data-pl-popover][1]")
    expect(field.locator("[data-pl-pop-btn]")).to_have_text("Leagues: SMK")
    expect(field.locator("[data-pl-pop-panel]")).to_be_visible()  # reopened after the swap
