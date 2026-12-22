"""The archive page lists the enquiries archiving deletes (#692) in a box that scrolls, and the
keyboard reaches and scrolls it."""

import pytest
from django.urls import reverse
from playwright.sync_api import expect

from core.enquiries import service
from core.enquiries.models import Enquiry
from core.tests.factories import PersonFactory, UserFactory

TABS = 120  # more than the page has links before the box


@pytest.mark.usefixtures("archive_deletes_data")  # the list shows what archiving deletes
def test_the_enquiry_list_scrolls_and_the_keyboard_reaches_it(host_page, smoke):
    tournament = smoke.tournament
    ada = PersonFactory(
        tournament=tournament,
        first_name="Ada",
        last_name="Lovelace",
        email="ada@home.test",
        user=UserFactory(email="ada@work.test"),
    )
    for n in range(1, 21):
        service.open_enquiry(
            tournament,
            source=Enquiry.Source.QUESTION,
            from_email="ada@work.test",
            from_name="Ada Lovelace",
            subject=f"Question {n}",
            body="?",
            person=ada,
            asker=ada.user,
        )
    page = host_page
    page.goto(reverse("tournament:archive", kwargs={"slug": tournament.slug}))

    box = page.locator("#archive-enquiry-list")
    expect(box.get_by_role("link", name="Question 20")).to_be_visible()
    assert box.evaluate("el => el.scrollHeight > el.clientHeight + 100")
    expect(box.get_by_role("link", name="Question 1", exact=True)).not_to_be_in_viewport()

    for _ in range(TABS):
        page.keyboard.press("Tab")
        if page.evaluate("document.activeElement.id") == "archive-enquiry-list":
            break
    expect(box).to_be_focused()
    page.keyboard.press("End")
    expect(box.get_by_role("link", name="Question 1", exact=True)).to_be_in_viewport()
    expect(box.get_by_role("columnheader", name="Subject")).to_be_in_viewport()
