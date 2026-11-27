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


def test_home_lists_each_linked_team_with_its_tournament_and_portal(client):
    from core.tests.factories import TeamFactory, make_rescue_league
    from documents.portal import portal_url

    user = UserFactory()
    past = datetime.date(2020, 5, 1)
    archived = TournamentFactory(
        name="Old Private Cup", is_public=False, is_archived=True, start_date=past, end_date=past
    )
    teams = [
        TeamFactory(name=name, league=make_rescue_league(tournament))
        for name, tournament in (
            ("Bolts", archived),
            ("Sparks", TournamentFactory(name="Open Cup")),
        )
    ]
    for team in teams:
        team.contacts.create(email=user.email.upper(), kind="mentor")
    client.force_login(user)
    yours = _section(client.get("/").content.decode(), "teams")
    for text in ("Bolts", "Sparks", "Old Private Cup", "Open Cup", "Finished"):
        assert text in yours
    for team in teams:
        assert f'href="{portal_url(team)}"' in yours
    client.force_login(UserFactory())
    assert "Your teams" not in client.get("/").content.decode()


def test_a_current_team_card_shows_its_next_published_item(client):
    from core.tests.factories import TeamFactory, make_event_block, make_rescue_league

    user = UserFactory()
    today = datetime.date.today()
    tournament = TournamentFactory(
        start_date=today - datetime.timedelta(days=1), end_date=today + datetime.timedelta(days=2)
    )
    league = make_rescue_league(tournament)
    team = TeamFactory(league=league)
    team.contacts.create(email=user.email, kind="mentor")
    make_event_block(
        tournament=tournament,
        league=league,
        date=today + datetime.timedelta(days=1),
        starts_at=datetime.time(10),
        ends_at=datetime.time(11),
        kind="interview",
        name="Team interview",
    )
    client.force_login(user)
    # From a page of the site: Home, not the active tournament (test_active_tournament.py).
    home = client.get("/", headers={"referer": "http://testserver/"})
    assert "Next: Team interview" in " ".join(home.content.decode().split())
