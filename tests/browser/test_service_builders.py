"""The public map builders (``/service/``) in a real browser, with nobody signed in: the same editor
core as the tournament pages, the map kept in the browser, Export and Import as files. Who may open
the routes and what the stateless POSTs answer are ``rescue/tests/test_public_builders.py``'s and
the access matrix's; the placement rules are the editor's own."""

from pathlib import Path

from playwright.sync_api import expect

from tests.browser.map_builder import arm, click, doc, drag, elements, tool, walls

DRAFT = "rcj-map-draft:public-maze"
MAP_FILE = (
    '{"format": "rcj-rescue-map", "version": 2, "league": "maze", "name": "Five by five", '
    '"size": {"width": 5, "length": 5, "floors": 1}}'
)


def open_public(page, live_server, kind="maze"):
    page.set_viewport_size({"width": 1500, "height": 1100})
    page.goto(f"{live_server.url}/service/{kind}/")
    page.wait_for_selector(".med-svg")
    page.evaluate("rcjEditor.view.fit()")  # a known scale before the first mouse move


def draw_a_wall(page):
    tool(page, "wall")
    drag(page, (1, 1), (2, 1))
    assert walls(page) == [(1, 1, 0, "north")]


def dialog_button(page, which):
    page.locator(f'.rcj-dialog [data-rcj="{which}"]').click()


def test_anyone_draws_walls_and_places_a_library_type(page, live_server):
    open_public(page, live_server)
    draw_a_wall(page)
    arm(page, "black")
    click(page, 1.5, 1.5)
    assert [e["tile"] for e in elements(page, "black")] == [[1, 1, 0]]
    assert page.evaluate("rcjEditor.env.ruleSet") is False
    expect(page.locator("[data-checks-summary]")).to_contain_text("Checks:")


def test_a_type_made_in_the_page_goes_into_the_map_and_can_be_placed(page, live_server):
    open_public(page, live_server)
    page.locator("[data-new-type] summary").click()
    page.locator("[data-nt-name]").fill("Traffic cone")
    page.locator('[data-nt-placement] [data-value="fill"]').click()
    page.locator('[data-nt-effect="no_entry"]').check()
    page.locator("[data-nt-add-field]").click()
    page.locator('[data-nt-field] input[type="text"]').fill("Colour of the cone")
    page.locator("[data-nt-create]").click()
    made = next(t for t in doc(page)["types"] if t["id"] == "traffic-cone")
    assert (made["placement"], made["link"], made["source"], made["group"]) == (
        "fill",
        None,
        "",
        "My types",
    )
    assert made["effects"]["no_entry"] is True and made["fields"][0]["key"] == "colour-of-the-cone"
    assert page.evaluate("rcjEditor.armed") == "traffic-cone"
    click(page, 2.5, 2.5)
    assert [e["tile"] for e in elements(page, "traffic-cone")] == [[2, 2, 0]]


def test_a_new_type_can_carry_the_start_role_only_on_a_whole_tile(page, live_server):
    open_public(page, live_server)
    page.locator("[data-new-type] summary").click()
    page.locator("[data-nt-name]").fill("Home")
    page.locator('[data-nt-role] [data-value="start"]').click()
    page.locator('[data-nt-placement] [data-value="wall"]').click()  # not a whole tile: no role
    expect(page.locator('[data-nt-role] [data-value="start"]')).to_be_disabled()
    page.locator('[data-nt-placement] [data-value="fill"]').click()
    page.locator('[data-nt-role] [data-value="start"]').click()
    page.locator("[data-nt-create]").click()
    made = next(t for t in doc(page)["types"] if t["id"] == "home")
    assert (made["placement"], made["role"]) == ("fill", "start")


def test_a_new_type_offers_only_what_applies_to_the_league_and_the_placement(page, live_server):
    open_public(page, live_server, "line")
    page.locator("[data-new-type] summary").click()
    assert page.locator('[data-nt-effect="no_entry"]').count() == 0
    assert page.locator("[data-nt-role]").count() == 0
    entrance = page.locator('[data-nt-effect="zone_entrance"]')
    expect(entrance).to_be_disabled()  # not on a tile edge yet
    page.locator('[data-nt-placement] [data-value="wall"]').click()
    expect(entrance).to_be_enabled()
    entrance.check()
    page.locator('[data-nt-placement] [data-value="icon"]').click()
    expect(entrance).to_be_disabled()
    assert not entrance.is_checked()


def test_the_name_of_a_new_type_is_asked_for(page, live_server):
    open_public(page, live_server)
    page.locator("[data-new-type] summary").click()
    page.locator("[data-nt-create]").click()
    expect(page.locator("[data-nt-error]")).to_contain_text("Give the type a name.")
    assert not [t for t in doc(page)["types"] if t.get("group") == "My types"]


def test_an_exported_file_opens_again_as_the_same_map(page, live_server):
    open_public(page, live_server)
    draw_a_wall(page)
    arm(page, "black")
    click(page, 1.5, 1.5)
    before = doc(page)
    with page.expect_download() as download:
        page.locator("[data-public-export]").click()
    text = Path(download.value.path()).read_text(encoding="utf-8")
    page.locator("[data-public-new]").click()  # a new map asks first
    dialog_button(page, "action")
    assert walls(page) == [] and elements(page) == []
    page.locator("[data-public-file]").set_input_files(
        files=[{"name": "map.json", "mimeType": "application/json", "buffer": text.encode()}]
    )
    page.wait_for_function("rcjEditor.doc.walls.length === 1")
    after = doc(page)
    assert (after["walls"], after["elements"], after["size"]) == (
        before["walls"],
        before["elements"],
        before["size"],
    )
    assert [t["id"] for t in after["types"]] == [t["id"] for t in before["types"]]


def test_a_file_that_is_no_map_is_refused_with_the_first_problem(page, live_server):
    open_public(page, live_server)
    page.locator("[data-public-file]").set_input_files(
        files=[{"name": "x.json", "mimeType": "application/json", "buffer": b'{"hello": 1}'}]
    )
    expect(page.locator("[data-builder-status]")).to_contain_text("not a map file of this site")
    assert walls(page) == []


def test_an_import_over_unexported_changes_asks_first(page, live_server):
    open_public(page, live_server)
    draw_a_wall(page)
    page.locator("[data-public-file]").set_input_files(
        files=[{"name": "m.json", "mimeType": "application/json", "buffer": MAP_FILE.encode()}]
    )
    dialog_button(page, "cancel")
    assert walls(page) == [(1, 1, 0, "north")]  # kept
    page.locator("[data-public-file]").set_input_files(
        files=[{"name": "m.json", "mimeType": "application/json", "buffer": MAP_FILE.encode()}]
    )
    dialog_button(page, "action")
    page.wait_for_function("rcjEditor.doc.size.width === 5")
    assert walls(page) == []


def test_the_last_map_comes_back_after_a_reload_and_leaving_with_changes_warns(page, live_server):
    open_public(page, live_server)
    draw_a_wall(page)
    page.locator("[data-builder-form] [name=name]").fill("Practice maze")
    page.wait_for_timeout(900)  # the draft is written a moment after the change
    kinds = []
    page.on("dialog", lambda d: (kinds.append(d.type), d.accept()))
    page.reload()
    assert kinds == ["beforeunload"]
    page.wait_for_selector(".med-svg")
    assert walls(page) == [(1, 1, 0, "north")]
    expect(page.locator("[name=name]")).to_have_value("Practice maze")


def test_leaving_after_an_export_does_not_warn_and_the_map_still_comes_back(page, live_server):
    open_public(page, live_server)
    draw_a_wall(page)
    with page.expect_download():
        page.locator("[data-public-export]").click()
    kinds = []
    page.on("dialog", lambda d: (kinds.append(d.type), d.accept()))
    page.reload()
    page.wait_for_selector(".med-svg")
    assert kinds == []
    assert walls(page) == [(1, 1, 0, "north")]


def test_a_new_map_asks_first_and_clears_what_the_browser_kept(page, live_server):
    open_public(page, live_server)
    draw_a_wall(page)
    page.wait_for_timeout(900)
    assert page.evaluate("(k) => localStorage.getItem(k)", DRAFT)
    page.locator("[data-public-new]").click()
    dialog_button(page, "cancel")
    assert walls(page) == [(1, 1, 0, "north")]
    page.locator("[data-public-new]").click()
    dialog_button(page, "action")
    assert walls(page) == []
    page.wait_for_timeout(900)
    assert page.evaluate("(k) => localStorage.getItem(k)", DRAFT) is None


def test_the_line_builder_opens_for_anyone_with_the_tile_tool(page, live_server):
    open_public(page, live_server, "line")
    expect(page.locator('[data-tool="tile"]')).to_be_visible()
    assert page.evaluate("[rcjEditor.env.public, rcjEditor.doc.league]") == [True, "line"]
