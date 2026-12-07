"""W3-E4: the referee list has no Windows column and no New referee button; the Referee card asks
for no times. #588: the referee card of the volunteer form shows only for the referee wish; a
referee's one page is their person's page, with the Referee card."""

import pytest
from playwright.sync_api import expect

from soccer.tests.factories import RefereeFactory


@pytest.mark.ledger("RF-01")
def test_ck_ref1_03_04_05_list_columns_and_no_times_on_the_referee_card(host_page, smoke):
    page = host_page
    RefereeFactory(
        tournament=smoke.tournament, person__first_name="Nora", person__last_name="NoTimes"
    )
    page.goto(f"/t/{smoke.tournament.slug}/referees/")
    expect(page.get_by_role("columnheader", name="Windows", exact=True)).to_have_count(0)
    expect(page.get_by_role("link", name="New referee", exact=False)).to_have_count(0)
    expect(page.get_by_role("link", name="Nora NoTimes", exact=False)).to_be_visible()
    page.get_by_role("link", name="Nora NoTimes", exact=False).click()  # the person's page
    card = page.locator("#referee")
    expect(card).to_be_visible()
    expect(card.locator('input[type="time"], input[type="datetime-local"]')).to_have_count(0)
    expect(page.get_by_text("First availability", exact=True)).to_have_count(0)
    assert (
        page.request.get(
            f"{page.url.split('/t/')[0]}/t/{smoke.tournament.slug}/referees/new/"
        ).status
        == 404
    )


def test_the_referee_card_shows_only_while_the_referee_wish_is_picked(
    page, context, live_server, smoke
):
    from django.conf import settings
    from django.test import Client

    from core.tests.factories import UserFactory

    tournament = smoke.tournament
    tournament.is_public = True
    tournament.save(update_fields=["is_public"])
    client = Client()
    client.force_login(UserFactory(first_name="Grace", last_name="Hopper"))
    cookie = client.cookies[settings.SESSION_COOKIE_NAME].value
    context.add_cookies(
        [{"name": settings.SESSION_COOKIE_NAME, "value": cookie, "url": live_server.url}]
    )
    page.goto(f"/t/{tournament.slug}/volunteer/")
    card = page.locator("[data-referee-card]")
    expect(card).to_be_hidden()
    page.get_by_role("button", name="Add Soccer: Referee").click()
    expect(card).to_be_visible()
    expect(card.get_by_text("Leagues you can referee", exact=True)).to_be_visible()
    page.get_by_role("button", name="Remove Soccer: Referee").click()
    expect(card).to_be_hidden()


def test_the_referee_card_on_the_person_page_saves_with_the_person(host_page, smoke):
    page = host_page
    referee = RefereeFactory(
        tournament=smoke.tournament, person__first_name="Ola", person__last_name="Card"
    )
    page.goto(f"/t/{smoke.tournament.slug}/referees/{referee.pk}/")  # the old URL forwards
    assert page.url.split("#")[0].endswith(f"/people/{referee.person_id}/edit/")
    card = page.locator("#referee")
    expect(card).to_be_visible()
    page.get_by_label("First name").fill("Olga")
    card.get_by_label("Organizations / schools").fill("Robo Club")
    page.get_by_role("button", name="Save").click()
    referee.refresh_from_db()
    referee.person.refresh_from_db()
    assert referee.organizations == ["Robo Club"]
    assert referee.person.first_name == "Olga"


def test_use_this_fills_the_referee_card_and_the_save_settles_the_row(host_page, smoke):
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
    row = page.locator("#upd-organizations")
    field = page.locator("#referee").get_by_label("Organizations / schools")
    expect(row).to_contain_text("Robo Club")
    expect(field).to_have_value("")

    row.get_by_role("button", name="Use this").click()
    expect(field).to_have_value("Robo Club")
    row.get_by_role("button", name="Use this").click()  # pressed again: undone
    expect(field).to_have_value("")
    row.get_by_role("button", name="Use this").click()
    page.get_by_role("button", name="Save").click()

    referee.refresh_from_db()
    assert referee.organizations == ["Robo Club"]
    page.goto(f"/t/{smoke.tournament.slug}/people/{referee.person_id}/edit/")
    expect(page.locator("#upd-organizations")).to_have_count(0)
