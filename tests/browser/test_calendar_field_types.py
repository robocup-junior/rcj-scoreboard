"""The Field types filter in the real calendar and on Fields & rooms (CA-026, LF-055): several
types at once, the columns and items follow without a reload, the URL keeps the choice."""

import datetime as dt
import re
import zoneinfo

from django.urls import reverse
from playwright.sync_api import expect

from core.fields import types as field_types
from core.models import Field
from core.tests.factories import FieldFactory
from tests.browser.conftest import assert_no_console_errors


def _at(tournament, hour):
    return dt.datetime.combine(
        tournament.start_date, dt.time(hour), tzinfo=zoneinfo.ZoneInfo(tournament.timezone)
    )


def _tick(page, code):
    page.locator(f'#cal2-field-types input[value="{code}"]').check()


def test_field_types_filter_on_the_calendar_and_on_fields_and_rooms(host_page, smoke):
    page = host_page
    page.set_viewport_size({"width": 1600, "height": 1000})
    t = smoke.tournament
    field_types.add_type(t, "Mini", group="soccer")
    single = FieldFactory(tournament=t, name="Single field", table_type="1v1")
    double = FieldFactory(tournament=t, name="Double field", table_type="2v2")
    FieldFactory(tournament=t, name="Line arena", group=Field.Group.RESCUE, table_type="line")
    first, second, third = smoke.matches
    for match, field, hour in ((first, single, 10), (second, double, 11), (third, None, 12)):
        match.field = field or match.field
        match.scheduled_start = _at(t, hour)
        match.save()

    page.goto(f"/t/{t.slug}/calendar/?day={t.start_date.isoformat()}")
    page.evaluate("window.__noReload = 1")
    page.locator("[data-field-type-summary]").click()
    for code in ("1v1", "2v2", "mini", "other", "line", "maze"):
        expect(page.locator(f'#cal2-field-types input[value="{code}"]')).to_be_visible()
    _tick(page, "1v1")
    _tick(page, "line")
    expect(page.locator("[data-field-type-summary]")).to_have_text("Field types: Soccer 1v1, Line")
    expect(page.locator('.cal2-lh[title="Single field"]')).to_be_visible()
    expect(page.locator('.cal2-lh[title="Line arena"]')).to_be_visible()
    expect(page.locator('.cal2-lh[title="Double field"]')).to_have_count(0)
    expect(page).to_have_url(re.compile(r"field_type=1v1%2Cline"))
    assert page.evaluate("window.__noReload") == 1

    page.reload()
    expect(page.locator('#cal2-field-types input[value="1v1"]')).to_be_checked()
    expect(page.locator('#cal2-field-types input[value="line"]')).to_be_checked()
    page.locator('[data-view-btn="list"]').click()
    expect(page.locator(f'[data-list-host] [data-item="match:{first.pk}"]')).to_be_visible()
    expect(page.locator(f'[data-list-host] [data-item="match:{second.pk}"]')).to_be_hidden()
    expect(page.locator(f'[data-list-host] [data-item="match:{third.pk}"]')).to_be_hidden()

    page.locator("[data-league-summary]").click()
    page.get_by_role("button", name="Clear filters", exact=True).click()
    expect(page.locator('#cal2-field-types input[value="1v1"]')).not_to_be_checked()
    expect(page.locator(f'[data-list-host] [data-item="match:{second.pk}"]')).to_be_visible()
    expect(page.locator("[data-field-type-summary]")).to_have_text("Field types: all")

    # Fields & rooms: the same filter; a rescue field is a column like a soccer field.
    page.goto(reverse("tournament:locations", kwargs={"slug": t.slug}) + "?field_type=line")
    expect(page.locator('.cal2-lhname b[title="Line arena"]')).to_be_visible()
    expect(page.locator('.cal2-lhname b[title="Double field"]')).to_have_count(0)
    page.locator("[data-field-type-summary]").click()
    _tick(page, "2v2")
    expect(page.locator('.cal2-lhname b[title="Double field"]')).to_be_visible()
    expect(page.locator('.cal2-lhname b[title="Single field"]')).to_have_count(0)
    expect(page).to_have_url(re.compile(r"field_type=(2v2%2Cline|line%2C2v2)"))
    assert_no_console_errors(page)
