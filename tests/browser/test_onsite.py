"""On site (Shape 6) as Everyone's layout: the sidebar opens it, the Volunteer pick list narrows
it, a cell checks in, the voucher follows the registration desk, and a tick is taken back only
after the question."""

from django.urls import reverse
from playwright.sync_api import expect

from core.people.models import Person
from core.people.onsite_models import CheckinPoint
from core.tests.factories import PersonFactory
from tests.browser.picklist import pick


def test_on_site_checks_in_gives_the_voucher_and_unticks_after_asking(host_page, smoke):
    tournament = smoke.tournament
    tournament.checkin_enabled = tournament.vouchers_enabled = True
    tournament.save()
    CheckinPoint.objects.create(tournament=tournament, name="Arrival")
    for first, last in (("Ada", "Lovelace"), ("Bob", "Other")):
        PersonFactory(
            tournament=tournament, first_name=first, last_name=last, status=Person.Status.APPROVED
        )
    page = host_page

    page.goto(reverse("tournament:people", kwargs={"slug": tournament.slug}))
    page.get_by_role("complementary", name="Primary navigation").get_by_role(
        "link", name="On site", exact=True
    ).click()
    rows = page.locator("table.onsite-list tbody tr")
    expect(rows).to_have_count(2)
    pick(page.locator("#fbar-person"), value=str(Person.objects.get(first_name="Ada").pk))
    expect(rows).to_have_count(1)
    page.keyboard.press("Escape")
    ada = rows.filter(has_text="Ada Lovelace")
    expect(ada).to_contain_text("After Arrival")  # no voucher before the registration desk

    ada.get_by_role("button", name="Check in at Arrival").click()
    expect(ada.get_by_role("button", name="Untick Arrival")).to_be_visible()
    ada.get_by_role("button", name="Give voucher").click()
    expect(ada.get_by_role("button", name="Untick voucher")).to_be_visible()

    ada.get_by_role("button", name="Untick Arrival").click()
    expect(page.locator(".rcj-dialog")).to_contain_text(
        "Take back the check-in of Ada Lovelace at Arrival?"
    )
    page.locator('.rcj-dialog [data-rcj="action"]').click()
    expect(ada.get_by_role("button", name="Check in at Arrival")).to_be_visible()
    expect(rows).to_have_count(1)  # the Volunteer filter is kept
