"""Browser check for a List node's field rows in its pop-up."""

from playwright.sync_api import expect

from tests.browser import rule_graph as rg
from tests.browser.picklist import pick


def _add_from_palette(page, name: str) -> str:
    page.get_by_role("button", name=name, exact=True).focus()
    page.keyboard.press("Enter")
    return rg.graph(page)["nodes"][-1]["id"]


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
