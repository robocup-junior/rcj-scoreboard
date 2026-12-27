"""The public map builders (``/service/``) in a real browser, with nobody signed in: the same editor
core as the tournament pages, the map kept in the browser, Export and Import as files. Who may open
the routes and what the stateless POSTs answer are ``rescue/tests/test_public_builders.py``'s and
the access matrix's; the placement rules are the editor's own."""

import json
from pathlib import Path

import pytest
from django.urls import reverse
from playwright.sync_api import expect

from tests.browser.conftest import shot
from tests.browser.map_builder import arm, click, doc, drag, elements, tool, walls

DRAFT = "rcj-map-draft:public-maze"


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


def new_type_form(page):
    """The 'new type' form, opened (it stays open once it is)."""
    if not page.locator("[data-new-type]").evaluate("d => d.open"):
        page.locator("[data-new-type] summary").click()


def draft_stored(page, text=None):
    """Wait for the builder's delayed local draft to be written (holding ``text``, if given)."""
    page.wait_for_function(
        "([k, t]) => { const v = localStorage.getItem(k); return !!v && (!t || v.includes(t)); }",
        arg=[DRAFT, text],
    )


def test_anyone_draws_walls_places_a_library_type_and_makes_a_type_of_their_own(page, live_server):
    open_public(page, live_server)
    # stage: draw walls and place a library type
    draw_a_wall(page)
    arm(page, "black")
    click(page, 1.5, 1.5)
    assert [e["tile"] for e in elements(page, "black")] == [[1, 1, 0]]
    assert page.evaluate("rcjEditor.env.ruleSet") is False
    expect(page.locator("[data-checks-summary]")).to_contain_text("Checks:")
    # stage: the name of a new type is asked for
    new_type_form(page)
    page.locator("[data-nt-create]").click()
    expect(page.locator("[data-nt-error]")).to_contain_text("Give the type a name.")
    assert not [t for t in doc(page)["types"] if t.get("group") == "My types"]
    # stage: a type made in the page goes into the map and can be placed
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
    # stage: a new type can carry the start role only on a whole tile
    new_type_form(page)
    page.locator("[data-nt-name]").fill("Home")
    page.locator('[data-nt-role] [data-value="start"]').click()
    page.locator('[data-nt-placement] [data-value="wall"]').click()  # not a whole tile: no role
    expect(page.locator('[data-nt-role] [data-value="start"]')).to_be_disabled()
    page.locator('[data-nt-placement] [data-value="fill"]').click()
    page.locator('[data-nt-role] [data-value="start"]').click()
    page.locator("[data-nt-create]").click()
    made = next(t for t in doc(page)["types"] if t["id"] == "home")
    assert (made["placement"], made["role"]) == ("fill", "start")


def test_the_map_is_kept_in_the_browser_and_exported_imported_and_started_anew(page, live_server):
    open_public(page, live_server)
    # stage: a file that is no map is refused with the first problem and the map stays
    untouched = doc(page)
    page.locator("[data-public-file]").set_input_files(
        files=[{"name": "x.json", "mimeType": "application/json", "buffer": b'{"hello": 1}'}]
    )
    expect(page.locator("[data-builder-status]")).to_contain_text("not a map file of this site")
    assert walls(page) == [] and doc(page) == untouched
    draw_a_wall(page)
    arm(page, "black")
    click(page, 1.5, 1.5)
    before = doc(page)
    # stage: the last map comes back after a reload and leaving with changes warns
    page.locator("[data-builder-form] [name=name]").fill("Practice maze")
    draft_stored(page, "Practice maze")
    kinds = []
    page.on("dialog", lambda d: (kinds.append(d.type), d.accept()))
    page.reload()
    assert kinds == ["beforeunload"]
    page.wait_for_selector(".med-svg")
    page.evaluate("rcjEditor.view.fit()")
    assert walls(page) == [(1, 1, 0, "north")]
    expect(page.locator("[name=name]")).to_have_value("Practice maze")
    # stage: an exported file opens again as the same map; leaving after an export does not warn
    with page.expect_download() as download:
        page.locator("[data-public-export]").click()
    text = Path(download.value.path()).read_text(encoding="utf-8")
    page.reload()
    page.wait_for_selector(".med-svg")
    page.evaluate("rcjEditor.view.fit()")
    assert kinds == ["beforeunload"]  # no second warning
    assert walls(page) == [(1, 1, 0, "north")]
    # stage: a new map asks first and clears what the browser kept
    draft_stored(page)
    page.locator("[data-public-new]").click()
    dialog_button(page, "cancel")
    assert walls(page) == [(1, 1, 0, "north")]
    page.locator("[data-public-new]").click()
    dialog_button(page, "action")
    assert walls(page) == [] and elements(page) == []
    page.wait_for_function("(k) => localStorage.getItem(k) === null", arg=DRAFT)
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
    # stage: opening a file over changes that were not exported asks first
    tool(page, "wall")
    drag(page, (2, 2), (3, 2))
    file = [{"name": "map.json", "mimeType": "application/json", "buffer": text.encode()}]
    page.locator("[data-public-file]").set_input_files(files=file)
    dialog_button(page, "cancel")
    assert len(walls(page)) == 2
    page.locator("[data-public-file]").set_input_files(files=file)
    dialog_button(page, "action")
    page.wait_for_function("rcjEditor.doc.walls.length === 1")
    assert walls(page) == [(1, 1, 0, "north")]


def test_the_line_builder_opens_for_anyone_and_offers_only_what_applies_to_a_new_type(
    page, live_server
):
    open_public(page, live_server, "line")
    expect(page.locator('[data-tool="tile"]')).to_be_visible()
    assert page.evaluate("[rcjEditor.env.public, rcjEditor.doc.league]") == [True, "line"]
    new_type_form(page)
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


@pytest.mark.parametrize("width", [1280, 390])
@pytest.mark.parametrize("kind", ["line", "maze"])
def test_a_visitor_draws_a_map_in_german(browser, live_server, kind, width):
    context = browser.new_context(
        locale="de-DE", viewport={"width": width, "height": 900}, accept_downloads=True
    )
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(live_server.url + reverse("rescue_public:home"))
    page.get_by_role("heading", name="Karten-Editoren").first.wait_for()
    shot(page, f"german-builders-{width}")
    page.goto(live_server.url + reverse(f"rescue_public:{kind}"))
    page.get_by_text("Klicke auf eine Kachel oder ein Element").first.wait_for()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    shot(page, f"german-{kind}-{width}")
    page.get_by_role("button", name="+ Etage").click()
    page.get_by_role("button", name="Etage 1 entfernen").wait_for()
    with page.expect_download() as download:
        page.get_by_text("JSON exportieren").first.click()
    document = json.loads(download.value.path().read_text("utf-8"))
    assert document["size"]["floors"] == 2
    assert not errors
    context.close()
