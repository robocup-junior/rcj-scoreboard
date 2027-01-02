"""Browser check for the to-do settings page: a changed line counts as unsaved, "Use the default"
and "Undo my changes" fill lines in without a save, and Save stores what is left."""

from django.urls import reverse
from playwright.sync_api import expect

from core.models import ReminderRule
from tests.browser.picklist import pick


def test_lines_are_edited_put_back_and_saved_together(host_page, smoke):
    page = host_page
    page.goto(
        reverse("tournament:todo_settings", args=[smoke.tournament.slug]) + "?kind=match_note"
    )
    bar = page.locator("[data-todo-set-save]")
    note = page.locator("[data-todo-kind=match_note]")
    results = page.locator("[data-todo-kind=enter_results]")
    expect(results.locator("[name=n_enter_results]")).to_be_hidden()  # as soon as it applies

    pick(results, "minutes")
    results.locator("[name=n_enter_results]").fill("45")
    note.locator("[name=w_match_note]").fill("2")
    expect(bar).to_contain_text("2 unsaved changes")
    expect(bar).to_be_in_viewport()
    note.get_by_role("button", name="Use the default").click()
    expect(note.locator("[name=w_match_note]")).to_have_value("4")
    expect(bar).to_contain_text("1 unsaved change")
    bar.get_by_role("button", name="Undo my changes").click()
    expect(results.locator("[name=n_enter_results]")).to_be_hidden()
    expect(bar).not_to_contain_text("unsaved")

    pick(results, "minutes")
    number = results.locator("[name=n_enter_results]")
    number.fill("")
    bar.get_by_role("button", name="Save").click()
    expect(results).to_contain_text("Enter a number.")
    expect(bar).to_contain_text("1 unsaved change")  # a refused save saved nothing
    # The refused save is the one failed request that is allowed.
    assert len(page.console_errors) == 1 and "400 (Bad Request)" in page.console_errors.pop()
    number.fill("45")
    bar.get_by_role("button", name="Save").click()
    expect(page.get_by_text("To-do settings saved.")).to_be_visible()
    [row] = ReminderRule.objects.filter(category__startswith="todo.")
    assert (row.category, row.reminders[0]["after_s"]) == ("todo.enter_results", 45 * 60)
