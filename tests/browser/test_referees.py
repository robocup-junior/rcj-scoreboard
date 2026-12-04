"""W3-E4: the referee list has no Windows column and no New referee button; the referee page
asks for no times. #588: the referee card of the volunteer form shows only for the referee wish."""

import pytest
from playwright.sync_api import expect

from soccer.tests.factories import RefereeFactory


@pytest.mark.ledger("RF-01")
def test_ck_ref1_03_04_05_list_columns_and_no_times_on_the_referee_page(host_page, smoke):
    page = host_page
    referee = RefereeFactory(
        tournament=smoke.tournament, person__first_name="Nora", person__last_name="NoTimes"
    )
    page.goto(f"/t/{smoke.tournament.slug}/referees/")
    expect(page.get_by_role("columnheader", name="Windows", exact=True)).to_have_count(0)
    expect(page.get_by_role("link", name="New referee", exact=False)).to_have_count(0)
    expect(page.get_by_role("link", name="Nora NoTimes", exact=False)).to_be_visible()
    page.goto(f"/t/{smoke.tournament.slug}/referees/{referee.pk}/")
    expect(page.locator('input[type="time"], input[type="datetime-local"]')).to_have_count(0)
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
