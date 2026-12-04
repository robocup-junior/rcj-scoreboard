"""A table marked closed on one day is shaded closed on that day only; a day with nothing set
borrows nothing from it."""

import datetime as dt

import pytest
from playwright.sync_api import expect

from core.tests.factories import FieldFactory
from soccer.models import FieldHoursDay
from tests.browser.picklist import pick


@pytest.mark.parametrize("closed_day", [0, 1], ids=["closed_first_day", "closed_second_day"])
def test_a_closed_day_is_shaded_on_that_day_and_not_on_the_unset_day(host_page, smoke, closed_day):
    page = host_page
    t = smoke.tournament
    table = FieldFactory(tournament=t, name="Table A")
    FieldHoursDay.objects.create(field=table, date=t.start_date + dt.timedelta(days=closed_day))
    page.goto(f"/t/{t.slug}/calendar/")

    for day in (0, 1):
        date = t.start_date + dt.timedelta(days=day)
        pick(page.locator("[data-day-select]"), value=date.isoformat())
        shading = page.locator(f'.cal2-dbody[data-day="{date.isoformat()}"] .cal2-closed')
        if day != closed_day:
            expect(page.locator(f'.cal2-dbody[data-day="{date.isoformat()}"]')).to_be_visible()
            expect(shading).to_have_count(0)
            continue
        expect(shading).to_have_count(1)
        # It covers the Table A column, not another one.
        column = page.locator('.cal2-lh[title="Table A"]').bounding_box()
        shade = shading.bounding_box()
        assert abs(shade["x"] - column["x"]) < 2
        assert abs(shade["width"] - column["width"]) < 2
