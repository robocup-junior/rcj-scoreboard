"""Scripts that listen to pick lists: Clear is a pick of the none row, and Enter in a dialog's
search box does not accept the dialog."""

from django.urls import reverse
from playwright.sync_api import expect

from core.web.widgets import PickList
from tests.browser.test_picklist_field import _mount

STATUS = [("", "Any"), ("a", "Alpha"), ("b", "Beta")]


def test_clear_on_a_single_list_fires_a_native_change_for_scripts_that_save_on_it(page):
    html = PickList(choices=STATUS, single=True, label="Status").render("status", "a", {"id": "st"})
    _mount(page, f'<form method="post">{html}</form>')
    page.evaluate(
        "window.changes = []; document.addEventListener('change', (e) =>"
        " window.changes.push(e.target.value));"
    )
    page.locator("[data-pl-pop-btn]").click()
    page.get_by_role("button", name="Clear").click()
    assert page.evaluate("window.changes") == [""]
    expect(page.locator("[data-pl-pop-btn]")).to_contain_text("Any")


def test_enter_in_the_search_of_a_dialog_list_does_not_accept_the_dialog(host_page, smoke):
    page = host_page
    page.goto(reverse("tournament:calendar", kwargs={"slug": smoke.tournament.slug}))
    page.wait_for_function("window.rcj && rcj.dialog")
    page.evaluate(
        "window.answer = null; rcj.dialog.ask({title: 'Move them?', action: 'Move', select:"
        " {label: 'Field', options: ['A', 'B', 'C', 'D', 'E', 'F'].map((x) => [x, 'Field ' + x])}})"
        ".then((r) => { window.answer = r; }); null"
    )
    dialog = page.locator(".rcj-dialog")
    opener = dialog.locator("[data-pl-pop-btn]")
    if opener.count():
        opener.click()
    search = dialog.get_by_role("searchbox")
    search.fill("Field C")
    search.press("Enter")
    expect(dialog).to_be_visible()
    assert page.evaluate("window.answer") is None
