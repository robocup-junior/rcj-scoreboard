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
    page.wait_for_function("window.submits.length === 3")  # every tick submits at once
    page.get_by_text("Outside").click()
    expect(panel).to_be_hidden()
    page.wait_for_timeout(400)
    assert page.evaluate("window.submits") == [
        "league=1",
        "league=1&league=2",
        "league=1&league=2&league=3",
    ]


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


def test_a_tick_made_while_the_filter_swap_is_in_flight_is_not_lost(host_page, smoke):
    page = host_page
    page.goto(f"/t/{smoke.tournament.slug}/activity/")
    # Hold every swap fetch back, so the second tick lands while the first one's is out.
    page.route(
        "**/activity/?*",
        lambda route: (
            page.wait_for_timeout(1500) or route.continue_()
            if route.request.headers.get("x-requested-with") == "tab-swap"
            else route.continue_()
        ),
    )
    field = page.locator("#fbar-team").locator("xpath=ancestor::*[@data-pl-popover][1]")
    field.locator("[data-pl-pop-btn]").click()
    boxes = field.locator("[data-pl-row] input[type=checkbox]")
    first, second = boxes.nth(0).get_attribute("value"), boxes.nth(1).get_attribute("value")
    boxes.nth(0).check()
    page.wait_for_timeout(1600)  # the swap lands within the second tick's debounce
    boxes.nth(1).check()
    page.wait_for_timeout(4000)
    assert f"team={first}" in page.url and f"team={second}" in page.url
    field = page.locator("#fbar-team").locator("xpath=ancestor::*[@data-pl-popover][1]")
    expect(field.locator("[data-pl-row] input:checked")).to_have_count(2)


def test_a_list_in_a_hand_rendered_form_is_named_by_the_label_before_it(page):
    rooms = PickList(choices=LEAGUES).render("rooms", [], {"id": "rooms"})
    _mount(
        page,
        f'<form method="post"><div><span class="form-label d-block">Rooms</span>{rooms}</div></form>',
    )
    page.get_by_role("button", name=re.compile("^Rooms")).click()
    expect(page.get_by_role("dialog", name="Rooms")).to_be_visible()


def _overlays(page, panel):
    """Every corner-inset point and the centre of the open panel hits the panel, not a page element."""
    return page.evaluate(
        """(sel) => {
          const p = document.querySelector(sel).getBoundingClientRect();
          const pts = [[.5, .5], [.1, .1], [.9, .1], [.1, .9], [.9, .9]];
          return pts.every(([x, y]) => {
            const el = document.elementFromPoint(p.left + p.width * x, p.top + p.height * y);
            return !!el && !!el.closest(sel);
          });
        }""",
        panel,
    )


def test_an_open_list_floats_over_a_clipping_card_and_the_next_card(page):
    pick = PickList(choices=LEAGUES * 4, rows=6, label="Role").render("r", [], {"id": "r"})
    _mount(
        page,
        f'<section style="overflow:hidden;border:1px solid #999"><form method="get">{pick}</form></section>'
        '<section style="position:relative;z-index:50;background:#eef;height:300px">Next card</section>',
    )
    page.get_by_role("button", name=re.compile("^Role")).click()
    expect(page.locator("[data-pl-pop-panel]")).to_be_visible()
    assert _overlays(page, "[data-pl-pop-panel]")
    # still the list that has the keyboard focus, and Escape closes it
    expect(page.get_by_role("searchbox")).to_be_focused()
    page.keyboard.press("Escape")
    expect(page.locator("[data-pl-pop-panel]")).to_be_hidden()


def test_an_open_list_in_a_scrolling_table_wrap_is_not_clipped(page):
    pick = PickList(choices=LEAGUES * 4, rows=6, label="Role").render("r", [], {"id": "r"})
    _mount(
        page,
        '<div class="table-wrap" style="overflow:auto;max-height:90px"><table class="table"><tr>'
        f'<td>{pick}</td></tr><tr><td style="height:200px">row</td></tr></table></div><p>after</p>',
    )
    page.get_by_role("button", name=re.compile("^Role")).click()
    expect(page.locator("[data-pl-pop-panel]")).to_be_visible()
    assert _overlays(page, "[data-pl-pop-panel]")


def test_an_open_list_near_the_bottom_flips_up_and_follows_the_field_on_scroll(page):
    pick = PickList(choices=LEAGUES * 4, rows=6, label="Role").render("r", [], {"id": "r"})
    _mount(
        page,
        f'<div style="height:1500px"></div><form method="get">{pick}</form><div style="height:20px"></div>',
    )
    page.set_viewport_size({"width": 900, "height": 500})
    page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
    button = page.get_by_role("button", name=re.compile("^Role"))
    button.click()
    panel = page.locator("[data-pl-pop-panel]")
    expect(panel).to_be_visible()
    box, field = panel.bounding_box(), button.bounding_box()
    assert box["y"] + box["height"] <= field["y"] + 1  # above the field: no room below
    assert box["y"] >= 0
    assert _overlays(page, "[data-pl-pop-panel]")
    page.mouse.wheel(0, -120)
    page.wait_for_timeout(150)
    moved, field2 = panel.bounding_box(), button.bounding_box()
    assert field2["y"] != field["y"]
    assert (
        abs(
            (field2["y"] - (moved["y"] + moved["height"]))
            - (field["y"] - (box["y"] + box["height"]))
        )
        < 3
    )


def test_the_team_edit_page_lists_open_in_front_of_the_cards_below(host_page, smoke):
    from core.tests.factories import TeamFactory

    page = host_page
    team = TeamFactory(league=smoke.league, name="Wolves")
    page.goto(f"/t/{smoke.tournament.slug}/leagues/{smoke.league.abbrev}/teams/{team.pk}/edit/")
    buttons = page.locator(".team-details-grid [data-pl-pop-btn]")
    expect(buttons).to_have_count(2)  # home region, other regions
    for index in range(2):
        buttons.nth(index).click()
        expect(page.locator("[data-pl-pop-panel]:not([hidden])")).to_be_visible()
        assert _overlays(page, "[data-pl-pop-panel]:not([hidden])")
        page.keyboard.press("Escape")
        expect(page.locator("[data-pl-pop-panel]:not([hidden])")).to_have_count(0)


def test_lists_in_one_fieldset_keep_their_own_label_and_a_bare_one_takes_the_legend(page):
    a = PickList(choices=LEAGUES).render("a", [], {"id": "a"})
    b = PickList(choices=LEAGUES).render("b", [], {"id": "b"})
    c = PickList(choices=LEAGUES).render("c", [], {"id": "c"})
    _mount(
        page,
        "<form method='post'><fieldset><legend>Leagues</legend>"
        f'<div><span class="form-label">Can referee</span>{a}</div>'
        f'<div><span class="form-label">Wants to referee</span>{b}</div>'
        f"<div>{c}</div></fieldset></form>",
    )
    names = page.evaluate(
        "[...document.querySelectorAll('[data-pl-pop-panel]')].map((p) => p.getAttribute('aria-label'))"
    )
    assert names == ["Can referee", "Wants to referee", "Leagues"]


def test_a_field_with_an_error_points_its_button_at_the_message(page):
    pick = PickList(choices=LEAGUES, label="Leagues").render(
        "l", [], {"id": "l", "aria-describedby": "l_error", "aria-invalid": "true"}
    )
    _mount(page, f'<form method="post">{pick}<span id="l_error">Choose a league.</span></form>')
    field = page.locator("[data-pl-pop-btn]")
    expect(field).to_have_attribute("aria-describedby", "l_error")
    expect(field).to_have_attribute("aria-invalid", "true")
    expect(field).to_have_accessible_description("Choose a league.")


def test_the_mail_audience_lists_have_names(host_page, smoke):
    page = host_page
    page.goto(f"/t/{smoke.tournament.slug}/mail/")
    expect(page.get_by_role("button", name=re.compile("^Audience"))).to_be_visible()
    expect(page.get_by_role("button", name=re.compile("^Additional people"))).to_be_visible()


def test_rows_of_lists_without_an_id_are_clickable_and_do_not_collide(page):
    one = PickList(choices=LEAGUES, rows=6, popover="One").render("same", [], {})
    two = PickList(choices=LEAGUES, rows=6, popover="Two").render("same", [], {})
    _mount(page, f'<form method="post">{one}{two}</form>')
    ids = page.evaluate("[...document.querySelectorAll('input[name=same]')].map((i) => i.id)")
    assert all(ids) and len(set(ids)) == len(ids) == 6
    page.get_by_role("button", name=re.compile("^Two")).click()
    page.locator("[data-pl-pop-panel]:not([hidden])").get_by_text("Rescue Line (RL)").click()
    assert page.evaluate(
        "[...document.querySelectorAll('input[name=same]:checked')].map((i) => i.closest('.pl-pop')"
        ".querySelector('[data-pl-pop-btn]').textContent)"
    ) == ["Two: RL"]
