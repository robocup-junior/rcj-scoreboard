"""Accommodation in the browser: the Blocks tab saying the beds no block holds, night by night,
and the nights picker saying the ticked nights as stays."""

import datetime

import pytest
from django.urls import reverse
from playwright.sync_api import expect

from core.people.accommodation_models import AccommodationBlock
from core.people.models import Person
from core.tests.factories import PersonFactory, UserFactory
from core.tests.test_accommodation import _bed
from tests.browser.test_people import _sign_in

THU, FRI, SAT = "2027-04-08", "2027-04-09", "2027-04-10"


@pytest.fixture
def tour(smoke):
    """Beds offered from Thu 8 to Sat 10 Apr 2027: three nights, the last until Sun 11."""
    tournament = smoke.tournament
    tournament.start_date, tournament.end_date = (
        datetime.date(2027, 4, 8),
        datetime.date(2027, 4, 10),
    )
    tournament.accommodation_enabled = True
    tournament.accommodation_total_beds = 4
    tournament.save(
        update_fields=[
            "start_date",
            "end_date",
            "accommodation_enabled",
            "accommodation_total_beds",
        ]
    )
    return tournament


def _url(name, tournament):
    return reverse(f"tournament:{name}", kwargs={"slug": tournament.slug})


def test_the_blocks_tab_says_the_beds_of_the_total_no_block_holds_night_by_night(host_page, tour):
    AccommodationBlock.objects.create(
        tournament=tour, name="Everyone else", beds=1, is_default=True
    )
    AccommodationBlock.objects.create(tournament=tour, name="Soccer", beds=2)
    host_page.goto(_url("accommodation_blocks", tour))
    said = host_page.locator("#accommodation-unblocked")

    expect(said).to_have_text(
        "Beds in no block: 1 on Thu 8 \u2013 Fri 9 Apr, 1 on Fri 9 \u2013 Sat 10 Apr and "
        "1 on Sat 10 \u2013 Sun 11 Apr. Give them to a block, or lower the total."
    )

    soccer = host_page.locator("[data-block-row]").filter(
        has=host_page.locator("input[value='Soccer']")
    )
    prefix = soccer.get_attribute("data-prefix")
    host_page.locator(f"[name='{prefix}-nights_differ']").check()
    friday = host_page.locator(f"[name='{prefix}-night_{FRI}']")
    expect(friday).to_have_attribute("placeholder", "2")
    friday.fill("3")

    expect(said).to_have_text(
        "Beds in no block: 1 on Thu 8 \u2013 Fri 9 Apr and 1 on Sat 10 \u2013 Sun 11 Apr. "
        "Give them to a block, or lower the total."
    )

    host_page.locator("[name='accommodation_total_beds']").fill("3")

    expect(said).to_be_hidden()


def test_the_nights_picker_says_the_ticked_nights_as_stays_and_marks_a_night_between(
    page, context, live_server, tour
):
    person = PersonFactory(tournament=tour, status=Person.Status.APPROVED, user=UserFactory())
    _bed(person, nights=[THU])
    _sign_in(context, live_server, person.user)
    page.goto(_url("volunteer_accommodation", tour))
    picker = page.locator("[data-nights-picker]")

    def bar(night):
        return picker.locator(".nights-bar", has=page.locator(f"input[value='{night}']"))

    expect(picker.locator(".nights-said")).to_have_text("1 night: Thu 8 \u2013 Fri 9.")

    bar(SAT).click()

    expect(picker.locator(".nights-said")).to_have_text(
        "2 nights: Thu 8 \u2013 Fri 9 and Sat 10 \u2013 Sun 11."
    )
    expect(bar(FRI).locator(".nights-mark")).to_have_text("no bed")

    bar(FRI).click()

    expect(picker.locator(".nights-said")).to_have_text("3 nights: Thu 8 \u2013 Sun 11.")
