"""The Ctrl K overlay in a browser: the keyboard, where focus goes, and the fields and editors
that keep Ctrl K to themselves."""

from django.urls import reverse
from playwright.sync_api import expect


def test_the_overlay_is_driven_by_the_keyboard_and_leaves_editors_alone(
    host_page, live_server, smoke
):
    page, slug = host_page, smoke.tournament.slug
    page.goto(live_server.url + reverse("tournament:dashboard", args=[slug]))
    opener = page.locator(".topbar [data-jump-open]")
    overlay = page.locator("#jump")
    box = page.get_by_role("combobox", name="Jump to")

    # Ctrl K opens it with the input focused; Tab stays inside; Esc gives the focus back.
    opener.focus()
    page.keyboard.press("Control+k")
    expect(box).to_be_focused()
    for _ in range(3):
        page.keyboard.press("Tab")
        assert page.evaluate("document.getElementById('jump').contains(document.activeElement)")
    page.keyboard.press("Escape")
    expect(overlay).to_be_hidden()
    expect(opener).to_be_focused()

    # While someone types in a field or an editor, Ctrl K stays theirs.
    for markup in ("<input id='probe'>", "<div id='probe' contenteditable>x</div>"):
        page.evaluate(
            "html => document.querySelector('.main').insertAdjacentHTML('afterbegin', html)",
            markup,
        )
        page.locator("#probe").focus()
        page.keyboard.press("Control+k")
        expect(overlay).to_be_hidden()
        page.evaluate("document.getElementById('probe').remove()")

    # Arrows move the selection, Enter opens it, and it is a recent place next time.
    page.keyboard.press("Control+k")
    box.fill("teams")
    options = overlay.get_by_role("option")
    expect(options.first).to_have_attribute("aria-selected", "true")
    page.keyboard.press("ArrowDown")
    page.keyboard.press("ArrowUp")
    expect(options.first).to_have_attribute("aria-selected", "true")
    teams = reverse("tournament:team_list_all", args=[slug])
    page.keyboard.press("Enter")
    page.wait_for_url("**" + teams + "*")
    page.keyboard.press("Control+k")
    expect(overlay.get_by_role("option").first).to_contain_text("Teams")
    page.keyboard.press("Escape")

    # On a phone the sidebar's button opens it, and closing returns there.
    page.set_viewport_size({"width": 390, "height": 800})
    page.locator(".nav-toggle").click()
    side = page.locator("#app-sidebar [data-jump-open]")
    side.click()
    expect(box).to_be_focused()
    overlay.get_by_role("button", name="Close").click()
    expect(side).to_be_focused()
