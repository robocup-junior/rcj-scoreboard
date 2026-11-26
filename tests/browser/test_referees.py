"""W3-E4: creating a referee asks for no times; the list has no Windows column."""

import pytest
from playwright.sync_api import expect

from soccer.models import Referee


@pytest.mark.ledger("RF-01")
def test_ck_ref1_03_04_05_create_without_times_and_list_columns(host_page, smoke):
    page = host_page
    page.goto(f"/t/{smoke.tournament.slug}/referees/new/")
    expect(page.locator('input[type="time"], input[type="datetime-local"]')).to_have_count(0)
    expect(page.get_by_text("First availability", exact=True)).to_have_count(0)
    page.get_by_label("First name", exact=True).fill("Nora")
    page.get_by_label("Last name", exact=True).fill("NoTimes")
    page.get_by_role("button", name="Create", exact=True).click()
    expect(page.get_by_role("heading", name="Nora NoTimes", exact=False)).to_be_visible()
    referee = Referee.objects.get(tournament=smoke.tournament, person__last_name="NoTimes")
    assert not referee.availability.exists()
    page.goto(f"/t/{smoke.tournament.slug}/referees/")
    expect(page.get_by_role("columnheader", name="Windows", exact=True)).to_have_count(0)
    expect(page.get_by_role("link", name="Nora NoTimes", exact=False)).to_be_visible()
