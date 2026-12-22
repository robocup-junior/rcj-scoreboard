"""A click on a Check in the judge screen designer goes to the problem and shows it: the tab, the page and device,
the row, tile or node scrolled into view and flashed, and the field the Check is about focused. What each Check
names (its `sel`) is tested beside the producers (rescue/tests/test_judge_flow_checks.py); here is what the page does
with it."""

import re

import pytest
from playwright.sync_api import expect

from tests.browser.judge_pages import open_designer

# Run in the page: change the draft as the organizer would (one Undo step); the server answers with the Checks.
CHANGE = """() => {
  const D = window.RCJDesigner, api = D.App.api;
  api.commit("Test change", () => {
    const doc = api.doc(), ctx = { api, doc, controls: api.controls(), data: api.data() };
    // a block the way the Blocks tab makes it, under a fixed id
    const add = (id, kind, label) => { D.BlockOps.addBlock(ctx, { kind, label, link: "" }); doc.blocks[doc.blocks.length - 1].id = id; };
    %s
  });
}"""

NO_LABEL = """
  for (let i = 0; i < 25; i++) add("fill_" + i, "text", "Filler " + i);
  add("zz_blk", "checkbox", "");"""
# a group nobody shows (the Run flow has no step for it), no block in it, and a block it could take
EMPTY_GROUP = """
  add("zz_loose", "text", "Loose");
  doc.groups.push({ id: "zz_grp", label: "Empty", members: [], origin: "stage" });
  D.Flow.ensureFlow(doc, "zz_grp");"""
NO_BLOCK_FOR_INPUT = """
  D.BlockOps.deleteBlock({ api, doc, controls: api.controls(), data: api.data() }, "in_exit");"""
BLOCK_ON_NO_PAGE = """
  doc.groups.forEach((g) => { g.members = g.members.filter((m) => m !== "in_exit"); });"""
GROUP_NOT_ON_PHONE = """
  doc.layouts.scoring.phone = doc.layouts.scoring.phone.filter((t) => t.ref !== "g:sc_last");"""
NODE_WITHOUT_INPUT = """
  doc.flows.sc_stretch.nodes.push({ id: "zz1", type: "act", do: "raise", tgt: "i:in_lop", scope: "stretch", n: 2, x: 40, y: 40 });"""
LIST_AT_ITS_LEAST = """
  Object.assign(doc.layouts.review.land.find((t) => t.ref === "f:rv_list"), { w: 328, h: 312 });"""

# the renderer's own answer is tested with the renderer; here it says the Scoring page does not fit on a portrait tablet
DOES_NOT_FIT = """
  window.RCJJudge.Renderer.overflows = (bundle, page, device) => page === "scoring" && device === "port";
  add("zz_ok", "text", "A change, so the page measures again");"""

ROW = '[data-row="{}"]'

# name: (what the draft gets, the Check's `sel`, the tab it lands on, what is flashed, what is focused or None)
KINDS = {
    "a block's empty label": (
        NO_LABEL,
        "blk:zz_blk#label",
        "blocks",
        ROW.format("blk:zz_blk"),
        "#bk-label",
    ),
    "a block's missing link": (
        NO_LABEL,
        "blk:zz_blk#link",
        "blocks",
        ROW.format("blk:zz_blk"),
        "#bk-link",
    ),
    "an empty group": (
        EMPTY_GROUP,
        "grp:zz_grp#members",
        "blocks",
        ROW.format("grp:zz_grp"),
        "#bk-g-add",
    ),
    "a rule input no block fills": (
        NO_BLOCK_FOR_INPUT,
        "np:in_exit",
        "blocks",
        ROW.format("new-block"),
        "#bk-n-label",
    ),
    "a block no page holds": (
        BLOCK_ON_NO_PAGE,
        "pal:b:in_exit",
        "screen",
        '[data-pal="b:in_exit"]',
        '[data-pal="b:in_exit"]',
    ),
    "a group missing on one device": (
        GROUP_NOT_ON_PHONE,
        "pal:g:sc_last@phone/scoring",
        "screen",
        '[data-pal="g:sc_last"]',
        '[data-pal="g:sc_last"]',
    ),
    "a node with no input": (
        NODE_WITHOUT_INPUT,
        "node:sc_stretch:zz1",
        "flow",
        "#rg-node-zz1",
        None,
    ),
    "a group the Run flow never shows": (
        EMPTY_GROUP,
        "flow:run",
        "flow",
        '.fw-sub-bar [aria-pressed="true"]',
        None,
    ),
    "a page that does not fit Try it's frame": (
        DOES_NOT_FIT,
        "$@port/scoring",
        "screen",
        "#jd-preview .jd-ot.is-selected",
        "#jd-preview .jd-ot.is-selected",
    ),
    "a Review list too short for the map": (
        LIST_AT_ITS_LEAST,
        "tile:f:rv_list@land",
        "screen",
        '#jd-preview .jd-ot[data-ref="f:rv_list"]',
        '#jd-preview .jd-ot[data-ref="f:rv_list"]',
    ),
}


@pytest.fixture
def designer(db, context, live_server, page):
    return open_designer(context, live_server, page)


def check_button(page, container, sel):
    """The Check's row, once the server has drawn it (the card opens when it holds work; a Note-only card stays closed)."""
    op = f'$="{sel[1:]}"' if sel[0] == "$" else f'="{sel}"'  # "$..." is the end of a Check's target
    button = page.locator(
        f"{container} [data-sel{op}], {container} [data-chk{op}]"
    ).first  # one problem may have several Checks
    expect(button).to_be_attached()
    if not button.is_visible():
        page.locator("details[data-card=checks] > summary").click()
    expect(button).to_be_visible()
    return button


def landed(page, tab, flashed, focused):
    expect(page.locator(f"#jd-panel-{tab}")).to_be_visible()
    target = page.locator(flashed)
    expect(target).to_be_visible()
    expect(target).to_be_in_viewport()
    expect(target).to_have_class(re.compile(r"\bjd-flash\b"))
    if focused:
        expect(page.locator(focused)).to_be_focused()


@pytest.mark.parametrize("kind", KINDS)
def test_a_click_on_a_check_goes_to_the_problem_and_shows_it(designer, kind):
    page = designer
    change, sel, tab, flashed, focused = KINDS[kind]
    page.evaluate(CHANGE % change)
    check_button(page, "#jd-cards", sel).click()
    landed(page, tab, flashed, focused)
    if sel.endswith("@port/scoring"):
        expect(page.locator('.jd-tools [data-device="port"]')).to_have_attribute(
            "aria-pressed", "true"
        )
    if sel.startswith("pal:g:sc_last@phone"):  # the page and device the Check is about are on show
        expect(page.locator('.jd-tools [data-device="phone"]')).to_have_attribute(
            "aria-pressed", "true"
        )
        expect(page.locator('.jd-tools [data-page="scoring"]')).to_have_attribute(
            "aria-pressed", "true"
        )
    if sel.startswith("tile:f:rv_list"):  # and the tile itself is the selected one
        expect(page.locator('.jd-tools [data-page="review"]')).to_have_attribute(
            "aria-pressed", "true"
        )
        expect(page.locator(flashed)).to_have_class(re.compile(r"\bis-selected\b"))


def test_a_check_about_an_element_type_that_feeds_no_rule_input_opens_its_edit_page(
    db, context, live_server, page
):
    """The Check is a link: the answer (a rule input for the type) is on the element type's page, not in the designer."""
    open_designer(context, live_server, page, flag=True)
    link = page.locator("#jd-cards a.jd-check", has_text="Element type Flag on this map")
    expect(link).to_be_attached()
    if not link.is_visible():
        page.locator("details[data-card=checks] > summary").click()
    link.click()
    expect(page).to_have_url(re.compile(r"/element-types/\d+/$"))
    expect(page.get_by_label("Name", exact=True)).to_have_value("Flag")


def test_the_flow_tabs_own_checks_go_to_the_node_the_same_way(designer):
    page = designer
    page.evaluate(CHANGE % NODE_WITHOUT_INPUT)
    check_button(page, "#jd-cards", "node:sc_stretch:zz1")  # the server has seen it
    page.locator("[data-tab=flow]").click()
    page.locator('[data-act="flow"][data-key="sc_stretch"]').click()
    check_button(page, ".fw-checks", "node:sc_stretch:zz1").click()
    landed(page, "flow", "#rg-node-zz1", None)
    expect(page.locator("#rg-node-zz1")).to_have_class(re.compile(r"\bis-selected\b"))
