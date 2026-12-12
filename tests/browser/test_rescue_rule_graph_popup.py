"""Browser checks for the rule graph pop-up: stale error notes, a late Apply answer for a pop-up
opened again, and a cancelled pointer press."""

from playwright.sync_api import expect

from tests.browser import rule_graph as rg

NOTE = '[data-field="value"] [data-field-error]'


def _loose_number(page):
    rg.bare_canvas(page, [("c1", "number", 20, 40)])
    page.evaluate(
        """() => RuleGraph.update((g) => {
            g.nodes.find((n) => n.id === "c1").settings = {};
        })"""
    )
    expect(page.get_by_role("list", name="Problems").get_by_text("needs a number")).to_be_visible()


def test_apply_errors_never_pile_up_or_outlive_the_fix(host_page, smoke):
    page = host_page
    rg.open_editor(page, smoke)
    _loose_number(page)
    dialog = rg.open_pop_up(page, "c1")
    expect(dialog.locator(NOTE)).to_have_count(1)  # the server-drawn note
    field = dialog.get_by_label("Number", exact=True)
    field.fill("1.1234567")
    dialog.get_by_role("button", name="Apply").click()
    expect(dialog.locator(NOTE)).to_have_count(1)
    expect(dialog.locator(NOTE)).to_contain_text("more than 6 decimals")
    field.fill("1.12345678")
    dialog.get_by_role("button", name="Apply").click()
    expect(dialog.locator(NOTE)).to_have_count(1)
    assert field.get_attribute("aria-invalid") == "true"
    field.fill("1.4")
    dialog.get_by_role("button", name="Apply").click()
    expect(dialog).to_be_hidden()
    assert rg.settings(page, "c1")["value"] == "1.4"


def test_a_late_apply_answer_for_a_node_opened_again_is_dropped(host_page, smoke):
    page = host_page
    rg.open_editor(page, smoke)
    rg.bare_canvas(page, [("a", "number", 20, 40)])
    page.evaluate(
        """() => RuleGraph.update((g) => {
            g.nodes.find((n) => n.id === "a").settings = {value: "3"};
        })"""
    )
    held = []
    page.route(
        "**/rules/**",
        lambda route: (
            held.append(route)
            if "action=apply" in (route.request.post_data or "")
            else route.continue_()
        ),
    )
    dialog = rg.open_pop_up(page, "a")
    dialog.get_by_label("Number", exact=True).fill("7")
    dialog.get_by_role("button", name="Apply").click()
    for _ in range(50):
        if held:
            break
        page.wait_for_timeout(100)
    assert held, "the apply request was never sent"
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    dialog = rg.open_pop_up(page, "a")
    held[0].continue_()
    page.unroute("**/rules/**")  # the second Apply goes through
    page.wait_for_timeout(500)
    assert rg.settings(page, "a")["value"] == "3"  # the stale answer was not applied
    field = dialog.get_by_label("Number", exact=True)
    expect(field).to_have_value("3")
    field.fill("5")
    dialog.get_by_role("button", name="Apply").click()
    expect(dialog).to_be_hidden()
    assert rg.settings(page, "a")["value"] == "5"


def test_a_cancelled_pointer_press_does_not_block_keyboard_selection(host_page, smoke):
    page = host_page
    rg.open_editor(page, smoke)
    rg.bare_canvas(page, [("a", "number", 20, 40), ("b", "round", 330, 40)])
    page.evaluate(
        """() => document.getElementById("rg-node-a")
            .dispatchEvent(new PointerEvent("pointerdown", {bubbles: true}))"""
    )
    page.evaluate("""() => document.dispatchEvent(new PointerEvent("pointercancel"))""")
    page.wait_for_timeout(100)
    page.locator("#rg-node-b").focus()
    expect(page.locator("#rg-node-b")).to_have_attribute("aria-current", "true")
