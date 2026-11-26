"""The home page: tournament cards per person."""

import datetime

import pytest

from core.tests.factories import TournamentFactory, UserFactory
from soccer.tests.factories import RefereeFactory

pytestmark = pytest.mark.django_db


def _section(html: str, gid: str) -> str:
    start = html.index(f'id="home-group-{gid}"')
    return html[start : html.find("</section>", start)]


def test_anonymous_sees_public_tournaments_as_cards_and_no_start_panels(client):
    TournamentFactory(is_public=True, name="Open Cup")
    TournamentFactory(is_public=False, name="Secret Cup")
    html = client.get("/").content.decode()
    assert "Open Cup" in _section(html, "others")
    assert "Secret Cup" not in html
    for gone in ("Join a tournament", "Organize a tournament", "Official duties", 'name="code"'):
        assert gone not in html


def test_linked_user_sees_their_private_tournament_with_role_once(client):
    user = UserFactory()
    mine = TournamentFactory(is_public=False, name="Club Cup")
    RefereeFactory(tournament=mine, person__user=user)
    TournamentFactory(is_public=True, name="Open Cup")
    client.force_login(user)
    html = client.get("/").content.decode()
    yours = _section(html, "yours")
    assert "Club Cup" in yours and ">Referee<" in yours
    assert "Open Cup" not in yours
    assert "Club Cup" not in _section(html, "others")


def test_only_six_past_tournaments_show_before_the_disclosure(client):
    start = datetime.date(2020, 1, 1)
    for year in range(8):
        day = start.replace(year=2010 + year)
        TournamentFactory(is_public=True, name=f"Past {2010 + year}", start_date=day, end_date=day)
    html = client.get("/").content.decode()
    shown, hidden = html.split("Show past tournaments")
    assert all(f"Past {y}" in shown for y in range(2012, 2018))
    assert "Past 2011" in hidden and "Past 2010" in hidden
