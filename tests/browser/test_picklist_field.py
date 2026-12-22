"""The closed pick list (core.web.widgets.PickList, static/js/picklist.js) in a real browser: a
field that shows the pick and opens the list; single closes on pick; no Apply; search from 5
rows; and without JavaScript the plain list still posts."""

import re

from django.conf import settings
from django.test import Client
from playwright.sync_api import expect

from core.web.widgets import PickList
from tests.browser.picklist import mount

ZONES = [(z, z) for z in ("Africa/Cairo", "America/Lima", "Asia/Tokyo", "Europe/Berlin", "UTC")]
LEAGUES = [(1, "Soccer Entry (SE)"), (2, "Soccer Lightweight (SL)"), (3, "Rescue Line (RL)")]


def _sections(page, **sections):
    """One bare page with the widget markup of each named section, in its own <section>."""
    mount(
        page,
        "".join(f'<section id="{name}">{html}</section>' for name, html in sections.items()),
    )
    return {name: page.locator(f"#{name}") for name in sections}


def test_the_closed_field_opens_picks_searches_and_posts(page):
    """One bare page, five sections; each stage is a rule of the closed pick list."""
    zone = PickList(choices=ZONES, single=True, label="Time zone")
    zone = zone.render("tz", "UTC", {"id": "tz"})  # an id: the rows' labels point at their inputs
    leagues = PickList(choices=LEAGUES, popover="Leagues").render("league", [], {"id": "lg"})
    select_all = PickList(choices=ZONES, select_all=True).render("z", ["UTC"], {"id": "z"})
    four = PickList(choices=[("", "None"), *ZONES[:4]], single=True).render("a", "", {"id": "a"})
    five = PickList(choices=ZONES).render("b", [], {"id": "b"})
    pick = PickList(choices=ZONES, single=True, label="Template").render("t", "", {"id": "t"})
    drop = PickList(choices=LEAGUES).render("d", [], {"id": "d"})
    sec = _sections(
        page,
        single=f'<form method="post">{zone}<button type="submit">Save</button></form>',
        tick=f'<form method="get" data-auto-submit>{leagues}<button type="submit">Filter</button></form>',
        every=f'<form method="post">{select_all}<button type="submit">Save</button></form>',
        search=f'<form method="post"><div id="four">{four}</div><div id="five">{five}</div></form>',
        details=(
            '<details open class="panel card-block"><summary>Card</summary><form method="get">'
            f'{pick}<button type="submit">Add</button></form></details>'
            f"<details data-drop open><summary>Leagues</summary>{drop}</details>"
        ),
    )
    reset = "window.submits = []"

    # Stage 1, a single field shows its pick and closes on a new one.
    s = sec["single"]
    field, panel = s.locator("[data-pl-pop-btn]"), s.locator("[data-pl-pop-panel]")
    expect(field).to_have_text("UTC")
    expect(field).to_have_attribute("aria-label", "Time zone: UTC")
    expect(panel).to_be_hidden()
    field.click()
    expect(field).to_have_attribute("aria-expanded", "true")
    search = s.get_by_role("searchbox")
    expect(search).to_be_focused()  # five zones: a search box
    search.fill("tok")
    s.get_by_text("Asia/Tokyo", exact=True).click()
    expect(panel).to_be_hidden()
    expect(field).to_have_text("Asia/Tokyo")
    expect(field).to_be_focused()
    # Keyboard: ArrowDown opens, the arrow keys move the pick without closing, Enter closes.
    page.keyboard.press("ArrowDown")
    expect(search).to_be_focused()
    search.fill("")
    page.keyboard.press("ArrowDown")
    expect(s.get_by_role("radio", name="Asia/Tokyo")).to_be_focused()
    page.keyboard.press("ArrowDown")
    expect(s.get_by_role("radio", name="Europe/Berlin")).to_be_checked()
    expect(panel).to_be_visible()
    page.keyboard.press("Enter")
    expect(panel).to_be_hidden()
    expect(field).to_have_text("Europe/Berlin")
    assert page.evaluate("window.submits") == []  # a POST form waits for its own Save
    field.click()
    page.keyboard.press("Escape")
    expect(panel).to_be_hidden()
    expect(field).to_be_focused()
    s.get_by_role("button", name="Save", exact=True).click()
    assert page.evaluate("window.submits") == ["tz=Europe%2FBerlin"]

    # Stage 2, a filter's ticks apply at once, with no Apply button.
    page.evaluate(reset)
    s = sec["tick"]
    field, panel = s.locator("[data-pl-pop-btn]"), s.locator("[data-pl-pop-panel]")
    expect(field).to_have_text("Leagues: all")
    field.click()
    expect(s.get_by_role("searchbox")).to_have_count(0)  # three rows: no search box
    expect(s.get_by_role("checkbox", name="Soccer Entry (SE)")).to_be_focused()
    expect(s.locator("button", has_text="Apply")).to_have_count(0)
    s.get_by_label("Soccer Entry (SE)").check()
    expect(field).to_have_text("Leagues: SE")
    page.wait_for_function("window.submits.length === 1")
    assert page.evaluate("window.submits") == ["league=1"]
    expect(panel).to_be_visible()  # multi: tick freely
    s.get_by_label("Soccer Lightweight (SL)").check()
    s.get_by_label("Rescue Line (RL)").check()
    expect(field).to_have_text("Leagues: 3 selected")
    page.wait_for_function("window.submits.length === 3")  # every tick submits at once
    page.clock.install()
    page.get_by_text("Outside").click()
    expect(panel).to_be_hidden()
    page.clock.fast_forward(1000)  # a late extra submit would show now
    assert page.evaluate("window.submits") == [
        "league=1",
        "league=1&league=2",
        "league=1&league=2&league=3",
    ]

    # Stage 3, "Select all" ticks the shown rows and posts only the values.
    page.evaluate(reset)
    s = sec["every"]
    field = s.locator("[data-pl-pop-btn]")
    expect(field).to_have_text("UTC")
    field.click()
    every = s.get_by_label("Select all")
    expect(every).to_be_visible()
    expect(every).to_have_js_property("indeterminate", True)  # one of five
    s.get_by_role("searchbox").fill("a")  # shows Africa, America and Asia, not Europe or UTC
    expect(s.locator("[data-pl-row]:visible")).to_have_count(3)
    every.check()
    expect(s.locator("[data-pl-row] input:checked")).to_have_count(4)  # and UTC from before
    expect(s.get_by_label("Europe/Berlin")).not_to_be_checked()
    s.get_by_role("searchbox").fill("")
    expect(every).to_have_js_property("indeterminate", True)
    every.check()
    expect(s.locator("[data-pl-row] input:checked")).to_have_count(5)
    expect(field).to_have_text("5 selected")
    every.uncheck()
    expect(s.locator("[data-pl-row] input:checked")).to_have_count(0)
    every.check()
    page.keyboard.press("Escape")  # the panel covers Save
    s.get_by_role("button", name="Save", exact=True).click()
    posted = page.evaluate("window.submits")[0]
    assert posted.count("z=") == 5 and "on" not in posted.split("&")[-1]  # no value for the tick

    # Stage 4, the search box comes at five rows.
    s = sec["search"]
    expect(s.locator("#four [data-pl-pop-btn]")).to_have_text("None")
    s.locator("#four [data-pl-pop-btn]").click()
    expect(s.locator("#four").get_by_role("searchbox")).to_have_count(0)
    s.locator("#five [data-pl-pop-btn]").focus()  # Tab out of an open panel closes it
    expect(s.locator("#four [data-pl-pop-panel]")).to_be_hidden()
    page.keyboard.press("Enter")
    expect(s.locator("#five").get_by_role("searchbox")).to_be_focused()
    page.keyboard.press("Escape")

    # Stage 5, a plain GET form and a card <details> hold a closed field that waits for its
    # button ("Add an interview" has its own button: a pick must not navigate).
    page.evaluate(reset)
    s = sec["details"]
    field = s.locator("details.card-block [data-pl-pop-btn]")
    expect(field).to_be_visible()
    field.click()
    s.get_by_text("Asia/Tokyo", exact=True).click()
    expect(field).to_have_text("Asia/Tokyo")
    page.clock.fast_forward(1000)  # a submit on a timer would show now
    assert page.evaluate("window.submits") == []
    s.get_by_role("button", name="Add", exact=True).click()
    assert page.evaluate("window.submits") == ["t=Asia%2FTokyo"]
    # A drop-down of the app's own keeps its list open and has no field button.
    expect(s.locator("details[data-drop] [data-pl-pop-btn]")).to_have_count(0)
    expect(s.locator("details[data-drop]").get_by_label("Soccer Entry (SE)")).to_be_visible()


def test_lists_are_named_by_their_label_legend_or_error_and_rows_have_ids(page):
    rooms = PickList(choices=LEAGUES).render("rooms", [], {"id": "rooms"})
    a = PickList(choices=LEAGUES).render("a", [], {"id": "a"})
    b = PickList(choices=LEAGUES).render("b", [], {"id": "b"})
    c = PickList(choices=LEAGUES).render("c", [], {"id": "c"})
    bad = PickList(choices=LEAGUES, label="Leagues").render(
        "l", [], {"id": "l", "aria-describedby": "l_error", "aria-invalid": "true"}
    )
    one = PickList(choices=LEAGUES, rows=6, popover="One").render("same", [], {})
    two = PickList(choices=LEAGUES, rows=6, popover="Two").render("same", [], {})
    sec = _sections(
        page,
        hand=f'<form method="post"><div><span class="form-label d-block">Rooms</span>{rooms}</div></form>',
        fieldset=(
            "<form method='post'><fieldset><legend>Leagues</legend>"
            f'<div><span class="form-label">Can referee</span>{a}</div>'
            f'<div><span class="form-label">Wants to referee</span>{b}</div>'
            f"<div>{c}</div></fieldset></form>"
        ),
        error=f'<form method="post">{bad}<span id="l_error">Choose a league.</span></form>',
        bare=f'<form method="post">{one}{two}</form>',
    )
    # A list in a hand-rendered form is named by the label before it.
    sec["hand"].get_by_role("button", name=re.compile("^Rooms")).click()
    expect(page.get_by_role("dialog", name="Rooms")).to_be_visible()
    page.keyboard.press("Escape")
    # Lists in one fieldset keep their own label; a bare one takes the legend.
    names = sec["fieldset"].evaluate(
        "(s) => [...s.querySelectorAll('[data-pl-pop-panel]')].map((p) => p.getAttribute('aria-label'))"
    )
    assert names == ["Can referee", "Wants to referee", "Leagues"]
    # A field with an error points its button at the message.
    field = sec["error"].locator("[data-pl-pop-btn]")
    expect(field).to_have_attribute("aria-describedby", "l_error")
    expect(field).to_have_attribute("aria-invalid", "true")
    expect(field).to_have_accessible_description("Choose a league.")
    # Rows of lists without an id are clickable and do not collide.
    ids = page.evaluate("[...document.querySelectorAll('input[name=same]')].map((i) => i.id)")
    assert all(ids) and len(set(ids)) == len(ids) == 6
    sec["bare"].get_by_role("button", name=re.compile("^Two")).click()
    sec["bare"].locator("[data-pl-pop-panel]:not([hidden])").get_by_text("Rescue Line (RL)").click()
    assert page.evaluate(
        "[...document.querySelectorAll('input[name=same]:checked')].map((i) => i.closest('.pl-pop')"
        ".querySelector('[data-pl-pop-btn]').textContent)"
    ) == ["Two: RL"]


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


def test_an_open_list_floats_over_clipping_cards_and_tables_and_flips_up_near_the_bottom(page):
    def pick(id_):
        return PickList(choices=LEAGUES * 4, rows=6, label="Role").render(id_, [], {"id": id_})

    sec = _sections(
        page,
        clip=(
            f'<div style="overflow:hidden;border:1px solid #999"><form method="get">{pick("r1")}</form></div>'
            '<div style="position:relative;z-index:50;background:#eef;height:300px">Next card</div>'
        ),
        wrap=(
            '<div class="table-wrap" style="overflow:auto;max-height:90px"><table class="table"><tr>'
            f'<td>{pick("r2")}</td></tr><tr><td style="height:200px">row</td></tr></table></div><p>after</p>'
        ),
        low=f'<div style="height:1500px"></div><form method="get">{pick("r3")}</form><div style="height:20px"></div>',
    )
    # Stage 1, an open list floats over a clipping card and the next card.
    panel = sec["clip"].locator("[data-pl-pop-panel]")
    sec["clip"].get_by_role("button", name=re.compile("^Role")).click()
    expect(panel).to_be_visible()
    assert _overlays(page, "#clip [data-pl-pop-panel]")
    # still the list that has the keyboard focus, and Escape closes it
    expect(sec["clip"].get_by_role("searchbox")).to_be_focused()
    page.keyboard.press("Escape")
    expect(panel).to_be_hidden()

    # Stage 2, an open list in a scrolling table wrap is not clipped.
    sec["wrap"].get_by_role("button", name=re.compile("^Role")).click()
    expect(sec["wrap"].locator("[data-pl-pop-panel]")).to_be_visible()
    assert _overlays(page, "#wrap [data-pl-pop-panel]")
    page.keyboard.press("Escape")
    expect(sec["wrap"].locator("[data-pl-pop-panel]")).to_be_hidden()

    # Stage 3, near the bottom the list flips up and follows the field on scroll.
    page.set_viewport_size({"width": 900, "height": 500})
    page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
    button = sec["low"].get_by_role("button", name=re.compile("^Role"))
    button.click()
    panel = sec["low"].locator("[data-pl-pop-panel]")
    expect(panel).to_be_visible()
    box, field = panel.bounding_box(), button.bounding_box()
    assert box["y"] + box["height"] <= field["y"] + 1  # above the field: no room below
    assert box["y"] >= 0
    assert _overlays(page, "#low [data-pl-pop-panel]")
    page.mouse.wheel(0, -120)
    # The panel follows on the frame after the scroll: wait two frames, not a fixed time.
    page.evaluate("new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)))")
    moved, field2 = panel.bounding_box(), button.bounding_box()
    assert field2["y"] != field["y"]
    assert (
        abs(
            (field2["y"] - (moved["y"] + moved["height"]))
            - (field["y"] - (box["y"] + box["height"]))
        )
        < 3
    )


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


def test_the_activity_filters_apply_on_tick_and_a_tick_during_a_swap_is_not_lost(host_page, smoke):
    page = host_page
    page.goto(f"/t/{smoke.tournament.slug}/activity/")
    # Stage 1, the league filter applies on tick.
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

    # Stage 2, a tick made while the first swap is in flight is not lost. Hold the first swap
    # back; the second tick lands within the 300 ms tick debounce, so release it at once.
    held = []

    def hold_first_swap(route):
        if route.request.headers.get("x-requested-with") == "tab-swap" and not held:
            held.append(route)
        else:
            route.continue_()

    page.route("**/activity/?*", hold_first_swap)
    field = page.locator("#fbar-team").locator("xpath=ancestor::*[@data-pl-popover][1]")
    field.locator("[data-pl-pop-btn]").click()
    boxes = field.locator("[data-pl-row] input[type=checkbox]")
    first, second = boxes.nth(0).get_attribute("value"), boxes.nth(1).get_attribute("value")
    with page.expect_request(lambda r: r.headers.get("x-requested-with") == "tab-swap"):
        boxes.nth(0).check()
    boxes.nth(1).check()
    assert held, "the first swap was not held"
    held[0].continue_()
    both = re.compile(rf"(?=.*team={first})(?=.*team={second})")
    expect(page).to_have_url(both)
    field = page.locator("#fbar-team").locator("xpath=ancestor::*[@data-pl-popover][1]")
    expect(field.locator("[data-pl-row] input:checked")).to_have_count(2)
