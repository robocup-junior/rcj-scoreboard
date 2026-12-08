"""Browser checks for the rule graph editor's generic math nodes: numbers and arithmetic, a List's
columns ("per row") and the problems the check names for them."""

from playwright.sync_api import expect

from tests.browser import rule_graph as rg
from tests.browser.picklist import pick


def _problems(page):
    return page.get_by_role("list", name="Problems")


def _add_from_palette(page, name: str) -> str:
    page.get_by_role("button", name=name, exact=True).focus()
    page.keyboard.press("Enter")
    return rg.graph(page)["nodes"][-1]["id"]


def _delete_link(page, link_id: str):
    page.locator(f"#rg-link-{link_id}").focus()
    page.keyboard.press("Delete")
    page.wait_for_function("RuleGraph.state.graph.links.length === 0")


def test_a_number_and_a_count_are_multiplied_into_the_final_score(host_page, smoke):
    page = host_page
    page.set_viewport_size({"width": 1600, "height": 1000})
    rg.open_editor(page, smoke)
    rg.bare_canvas(
        page, [("n7", "number", 20, 40), ("c", "count", 20, 200), ("m", "multiply", 330, 100)]
    )
    dialog = rg.open_pop_up(page, "n7")
    dialog.get_by_label("Number", exact=True).fill("7")
    dialog.get_by_role("button", name="Apply").click()
    expect(dialog).to_be_hidden()
    expect(page.locator("#rg-node-n7 .rg-node-sum")).to_have_text("7")
    expect(page.locator("#rg-node-m .rg-node-sum")).to_have_text("\u00d7 all")
    rg.drag(page, rg.port(page, "n7", "value"), rg.port(page, "m", "factors"))
    page.wait_for_function("RuleGraph.state.graph.links.length === 1")
    rg.drag(page, rg.port(page, "c", "count"), rg.port(page, "m", "factors"))
    page.wait_for_function("RuleGraph.state.graph.links.length === 2")
    rg.drag(page, rg.port(page, "m", "out"), rg.port(page, "final", "score"))
    page.wait_for_function("RuleGraph.state.graph.links.length === 3")
    assert {link["type"] for link in rg.graph(page)["links"]} == {"number"}
    # The Count reads no judge field here: a note, never an error.
    expect(_problems(page).locator("li[data-level=note]")).to_have_count(1)
    expect(_problems(page).locator("li[data-level=error]")).to_have_count(0)


def test_a_list_with_a_choice_field_shows_its_ports_after_apply(host_page, smoke):
    page = host_page
    rg.open_editor(page, smoke)
    list_id = _add_from_palette(page, "List")
    list_node = page.locator(rg.node(list_id))
    expect(list_node.locator(".rg-port")).to_have_count(0)
    dialog = rg.open_pop_up(page, list_id)
    field = dialog.locator('[data-field="fields"]')
    field.locator(":scope > [data-rows-add]").click()
    row = field.locator("tbody[data-rows] > tr[data-row]").first
    row.locator(':scope > [data-col="key"] input').fill("kind")
    row.locator(':scope > [data-col="label"] input').fill("Kind")
    # The options only matter for a choice: hidden until the row's kind is one.
    options_cell = row.locator(':scope > [data-col="options"]')
    expect(options_cell).to_be_hidden()
    pick(row.locator(':scope > [data-col="kind"]'), value="choice")
    expect(options_cell).to_be_visible()
    for _ in range(3):
        options_cell.locator("[data-rows-add]").click()
    options = options_cell.locator("tr[data-row]")
    expect(options).to_have_count(3)
    options.nth(1).get_by_role("button", name="Remove row").click()
    expect(options).to_have_count(2)
    options_cell.locator("[data-rows-add]").click()  # a row added after a removal gets a new index
    expect(options).to_have_count(3)
    ids = dialog.evaluate(
        "d => [...d.querySelectorAll('[id]')].map((e) => e.id).filter((id) => id)"
    )
    assert len(ids) == len(set(ids))
    options.nth(1).get_by_role("button", name="Remove row").click()
    for i, (key, label) in enumerate([("live", "Live"), ("dead", "Dead")]):
        options.nth(i).locator('[data-col="key"] input').fill(key)
        options.nth(i).locator('[data-col="label"] input').fill(label)
    dialog.get_by_role("button", name="Apply").click()
    expect(dialog).to_be_hidden()
    (stored,) = rg.settings(page, list_id)["fields"]
    assert (stored["key"], stored["label"], stored["kind"]) == ("kind", "Kind", "choice")
    assert stored["options"] == [{"key": "live", "label": "Live"}, {"key": "dead", "label": "Dead"}]
    # One yes / no column per option, drawn on the node as soon as the server has described them.
    expect(list_node.locator(".rg-port")).to_have_count(2)
    expect(list_node.locator(".rg-port-label")).to_have_text(["Kind: Live", "Kind: Dead"])
    expect(list_node.locator(".rg-rowmark")).to_have_count(2)
    # A column is not a value of its own: the pop-up says "per row" too.
    dialog = rg.open_pop_up(page, list_id)
    expect(dialog.locator("[data-connections]").get_by_text("per row").first).to_be_visible()


def test_a_column_wired_into_the_final_score_names_the_fix(host_page, smoke):
    page = host_page
    page.set_viewport_size({"width": 1600, "height": 1000})
    rg.open_editor(page, smoke)
    rg.bare_canvas(page, [("l1", "list", 20, 40)])
    page.evaluate(
        """() => RuleGraph.update((g) => {
            g.nodes.find((n) => n.id === "l1").settings.fields = [
              {key: "tiles", label: "Tiles", kind: "count", min: 0, max: null}];
        })"""
    )
    page.wait_for_function(
        "(RuleGraph.state.ports.l1 || []).some((p) => p.id === 'tiles' && p.shape === 'row')"
    )
    rg.drag(page, rg.port(page, "l1", "tiles"), rg.port(page, "final", "score"))
    page.wait_for_function("RuleGraph.state.graph.links.length === 1")
    expect(page.locator(".rg-link.is-column")).to_have_count(1)
    entry = _problems(page).get_by_role("button", name="add a Sum or Count")
    expect(entry).to_be_visible()
    entry.focus()
    page.keyboard.press("Enter")  # the problem opens the Final score
    expect(page.locator("#rg-dialog #rg-popup-title")).to_have_text("Final score")
    page.keyboard.press("Escape")
    expect(page.locator("#rg-dialog")).to_be_hidden()
    # Fix it: a Sum between the column and the Final score.
    _delete_link(page, rg.graph(page)["links"][0]["id"])
    total = _add_from_palette(page, "Sum")
    rg.connect(page, "l1", "tiles", f"{total}/in")
    rg.connect(page, total, "out", "final/score")
    expect(_problems(page).get_by_text("add a Sum or Count")).to_have_count(0)
    expect(_problems(page).locator("li[data-level=error]")).to_have_count(0)


def test_a_fraction_at_the_final_score_asks_for_a_round_node(host_page, smoke):
    page = host_page
    page.set_viewport_size({"width": 1600, "height": 1000})
    rg.open_editor(page, smoke)
    rg.bare_canvas(page, [("n", "number", 20, 40)])
    dialog = rg.open_pop_up(page, "n")
    dialog.get_by_label("Number", exact=True).fill("1.5")
    dialog.get_by_role("button", name="Apply").click()
    expect(dialog).to_be_hidden()
    # The check answer redraws the node's ports: drag only after it.
    expect(page.locator("#rg-node-n .rg-node-sum")).to_have_text("1.5")
    rg.drag(page, rg.port(page, "n", "value"), rg.port(page, "final", "score"))
    page.wait_for_function("RuleGraph.state.graph.links.length === 1")
    expect(_problems(page).get_by_text("add a Round node")).to_be_visible()
    _delete_link(page, rg.graph(page)["links"][0]["id"])
    rounded = _add_from_palette(page, "Round")
    rg.connect(page, "n", "value", f"{rounded}/in")
    rg.connect(page, rounded, "out", "final/score")
    expect(_problems(page).get_by_text("add a Round node")).to_have_count(0)
    expect(_problems(page).locator("li[data-level=error]")).to_have_count(0)
