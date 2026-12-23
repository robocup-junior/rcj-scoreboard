"""W3-E4: the referee list has no Windows column and no New referee button; the Referee card asks
for no times. #588: a referee's one page is their person's page, with the Referee card (the card
of the volunteer form is in test_volunteer_application.py)."""

import pytest
from playwright.sync_api import expect

from soccer.tests.factories import RefereeFactory


@pytest.mark.ledger("RF-01")
def test_ck_ref1_03_04_05_the_referee_card_asks_no_times_use_this_fills_it_and_it_saves(
    host_page, smoke
):
    page = host_page
    referee = RefereeFactory(
        tournament=smoke.tournament,
        person__first_name="Uma",
        person__last_name="Rows",
        person__status="approved",
        person__referee_answers={"organizations": ["Robo Club"]},
        person__referee_answers_decided={"organizations": ["Elsewhere"]},
    )
    page.goto(f"/t/{smoke.tournament.slug}/people/{referee.person_id}/edit/")
    card = page.locator("#referee")
    expect(card).to_be_visible()
    # The card asks for no times (the list's columns are server wording, not checked here).
    expect(card.locator('input[type="time"], input[type="datetime-local"]')).to_have_count(0)

    # "Use this" fills the card, pressed again undoes it; the card saves with the person.
    row = page.locator("#upd-organizations")
    field = card.get_by_label("Organizations / schools")
    expect(row).to_contain_text("Robo Club")
    expect(field).to_have_value("")
    row.get_by_role("button", name="Use this").click()
    expect(field).to_have_value("Robo Club")
    row.get_by_role("button", name="Use this").click()  # pressed again: undone
    expect(field).to_have_value("")
    row.get_by_role("button", name="Use this").click()
    page.get_by_label("First name").fill("Ursula")
    with page.expect_navigation():
        page.get_by_role("button", name="Save").click()

    referee.refresh_from_db()
    referee.person.refresh_from_db()
    assert referee.organizations == ["Robo Club"]
    assert referee.person.first_name == "Ursula"
    page.goto(page.url)  # the saved row has settled
    expect(page.locator("#upd-organizations")).to_have_count(0)
