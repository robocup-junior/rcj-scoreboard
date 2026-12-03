"""The soccer slot editor and the referee planner draw their pick lists as closed fields with rows."""

from django.urls import reverse
from playwright.sync_api import expect


def _open(page, group):
    field = page.get_by_role("group", name=group).locator("[data-pl-popover]")
    _draw(field)


def _draw(field):
    button = field.locator("[data-pl-pop-btn]")
    expect(button).to_be_visible()
    button.click()
    rows = field.locator("[data-pl-row] label")
    expect(rows.first).to_be_visible()
    # The form's CSS must not style the rows as text boxes.
    assert field.locator("[data-pl-row] input").first.bounding_box()["width"] < 30
    button.click()


def test_the_slot_editor_lists_draw_their_rows(host_page, smoke):
    number = smoke.matches[0].number
    host_page.goto(
        reverse("soccer:match_schedule", kwargs={"slug": smoke.tournament.slug, "number": number})
    )
    _open(host_page, "Field")
    _open(host_page, "Importance")


def test_the_referee_planner_stage_list_draws_its_rows(host_page, smoke):
    host_page.goto(reverse("soccer:referee_plan", kwargs={"slug": smoke.tournament.slug}))
    _draw(
        host_page.locator("[data-pl-popover]").filter(has=host_page.locator('input[name="stage"]'))
    )
