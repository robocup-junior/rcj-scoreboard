"""The home page: tournament cards per person."""

import datetime

import pytest

from core.tests.factories import TournamentFactory, UserFactory
from soccer.tests.factories import RefereeFactory
from tests.helpers import get_home

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]


def _section(html: str, gid: str) -> str:
    start = html.index(f'id="home-group-{gid}"')
    return html[start : html.find("</section>", start)]


def test_anonymous_sees_public_tournaments_as_cards_and_no_start_panels(client):
    TournamentFactory(is_public=True, name="Open Cup")
    TournamentFactory(is_public=False, name="Secret Cup")
    for year in range(7):
        day = datetime.date(2010 + year, 1, 1)
        TournamentFactory(is_public=True, name=f"Past {2010 + year}", start_date=day, end_date=day)
    html = client.get("/").content.decode()
    assert "Open Cup" in _section(html, "others")
    assert "Secret Cup" not in html
    for gone in ("Join a tournament", "Organize a tournament", "Official duties", 'name="code"'):
        assert gone not in html
    # Only six past tournaments show before the disclosure.
    shown, hidden = html.split("Show past tournaments")
    assert all(f"Past {y}" in shown for y in range(2011, 2017))
    assert "Past 2010" in hidden


def test_a_signed_in_user_sees_their_tournaments_and_teams_once(client):
    from core.tests.factories import TeamFactory, make_event_block, make_rescue_league
    from documents.portal import portal_url

    user = UserFactory()
    mine = TournamentFactory(is_public=False, name="Club Cup")
    RefereeFactory(tournament=mine, person__user=user)
    TournamentFactory(is_public=True, name="Open Cup")

    past = datetime.date(2020, 5, 1)
    archived = TournamentFactory(
        name="Old Private Cup", is_public=False, is_archived=True, start_date=past, end_date=past
    )
    today = datetime.date.today()
    current = TournamentFactory(
        name="Spark Cup",
        start_date=today - datetime.timedelta(days=1),
        end_date=today + datetime.timedelta(days=2),
    )
    teams = [
        TeamFactory(name=name, league=make_rescue_league(tournament))
        for name, tournament in (("Bolts", archived), ("Sparks", current))
    ]
    for team in teams:
        team.contacts.create(email=user.email.upper(), kind="mentor")
    make_event_block(
        tournament=current,
        league=teams[1].league,
        date=today + datetime.timedelta(days=1),
        starts_at=datetime.time(10),
        ends_at=datetime.time(11),
        kind="interview",
        name="Team interview",
    )
    client.force_login(user)
    html = get_home(client).content.decode()
    # Their private tournament shows with the role, once.
    yours = _section(html, "yours")
    assert "Club Cup" in yours and ">Referee<" in yours
    assert "Open Cup" not in yours
    assert "Club Cup" not in _section(html, "others")
    # Each linked team, with its tournament and portal; a current team shows its next item.
    teams_section = _section(html, "teams")
    for text in ("Bolts", "Sparks", "Old Private Cup", "Spark Cup", "Finished"):
        assert text in teams_section
    for team in teams:
        assert f'href="{portal_url(team)}"' in teams_section
    assert "Next: Team interview" in " ".join(html.split())
    client.force_login(UserFactory())
    assert "Your teams" not in client.get("/").content.decode()
