"""W3-E4: the referee list has no Windows column and no New referee button; the Referee card asks
for no times. #588: a referee's one page is their person's page, with the Referee card (the card
of the volunteer form is in test_volunteer_application.py)."""

import pytest
from playwright.sync_api import expect

from soccer.tests.factories import RefereeFactory


@pytest.mark.ledger("RF-01")
def test_ck_ref1_03_04_05_list_columns_no_times_on_the_referee_card_use_this_and_save(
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
    person_page = f"/t/{smoke.tournament.slug}/people/{referee.person_id}/edit/"
    # Stage 1 (list columns): the list links to the person's page, whose Referee card asks for no times.
    page.goto(f"/t/{smoke.tournament.slug}/referees/")
    expect(page.get_by_role("link", name="Uma Rows", exact=False)).to_be_visible()
    page.get_by_role("link", name="Uma Rows", exact=False).click()
    card = page.locator("#referee")
    expect(card).to_be_visible()
    expect(card.locator('input[type="time"], input[type="datetime-local"]')).to_have_count(0)
    expect(page.get_by_text("First availability", exact=True)).to_have_count(0)

    # Stage 2 ("Use this" fills the card, again undoes it) and stage 3 (the card saves with the
    # person).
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
    page.get_by_role("button", name="Save").click()

    referee.refresh_from_db()
    referee.person.refresh_from_db()
    assert referee.organizations == ["Robo Club"]
    assert referee.person.first_name == "Ursula"
    # Stage 4: the old referee URL forwards to the person's page; the saved row has settled.
    page.goto(f"/t/{smoke.tournament.slug}/referees/{referee.pk}/")
    assert page.url.split("#")[0].endswith(person_page)
    expect(page.locator("#upd-organizations")).to_have_count(0)
