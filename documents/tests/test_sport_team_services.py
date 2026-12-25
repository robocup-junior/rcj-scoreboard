"""A sport committee manages the Cabinet of its own sport only; hosts see all.

The committee tests run once per sport (``side``): its folders and the refusal of the other
sport's."""

from types import SimpleNamespace

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile

from core.models import League
from core.tests.factories import (
    LeagueFactory,
    TeamFactory,
    TournamentFactory,
    make_rescue_league,
)
from documents.models import CabinetFile
from documents.tests.factories import CabinetFileFactory
from tests.helpers import make_caller, url
from tests.world import module_world

pytestmark = pytest.mark.django_db


def build():
    tournament = TournamentFactory(is_public=False)
    rescue = make_rescue_league(tournament)
    soccer = LeagueFactory(tournament=tournament, abbrev="SC", league_type=League.Type.SOCCER)
    return {
        "tournament": tournament,
        "rescue": rescue,
        "soccer": soccer,
        "rescue_team": TeamFactory(league=rescue, name="RescueTeam"),
        "soccer_team": TeamFactory(league=soccer, name="SoccerTeam"),
    }


world = module_world(build)


def _side(world, sport):
    """The sport under test and the other one."""
    other = "soccer" if sport == "rescue" else "rescue"
    return SimpleNamespace(
        sport=sport,
        other_sport=other,
        committee=make_caller(f"{sport}.committee", world["tournament"]),
        league=world[sport],
        team=world[f"{sport}_team"],
        other_league=world[other],
        other_team=world[f"{other}_team"],
    )


def test_a_committee_manages_its_own_sports_cabinet_and_is_refused_the_others(
    client, world, media_root
):
    """One committee's whole visit: slow because every step is a request on the same cabinet."""
    tournament = world["tournament"]
    sport = "soccer"
    side = _side(world, sport)
    client.force_login(side.committee)
    browse = url("cabinet:browse", tournament)
    page = client.get(browse)
    assert page.status_code == 200
    html = page.content.decode()
    assert side.team.name in html
    assert side.other_team.name not in html
    assert {lg.abbrev for lg in page.context_data["leagues"]} == {side.league.abbrev}
    assert url("cabinet:league", side.league) in html
    other_league = url("cabinet:league", side.other_league)
    assert other_league not in html
    own = url("cabinet:sport", tournament, sport=side.sport)
    other = url("cabinet:sport", tournament, sport=side.other_sport)
    assert client.get(own).status_code == 200
    assert client.get(other).status_code == 403
    upload = SimpleUploadedFile("a.txt", b"hello", content_type="text/plain")
    assert client.post(other, {"file": upload}).status_code == 403
    nonsense = url("cabinet:sport", tournament, sport="nonsense")
    assert client.get(nonsense).status_code == 404

    page_url = url("cabinet:league", side.league)
    assert client.get(page_url).status_code == 200
    upload = SimpleUploadedFile("a.txt", b"hello", content_type="text/plain")
    assert client.post(page_url, {"file": upload}).status_code == 302
    cabinet_file = CabinetFile.objects.get(league=side.league)
    serve = url("cabinet:file", cabinet_file)
    served = client.get(serve)
    assert served.status_code == 200
    assert b"".join(served.streaming_content) == b"hello"
    assert client.post(page_url, {"delete": cabinet_file.pk}).status_code == 302
    assert not CabinetFile.objects.filter(tournament=tournament).exists()

    team_file = CabinetFileFactory(tournament=tournament, team=side.other_team)
    league_file = CabinetFileFactory(tournament=tournament, league=side.other_league)
    team_url = url("cabinet:team", side.other_team)
    league_url = url("cabinet:league", side.other_league)
    assert client.get(team_url).status_code == 403
    assert client.get(league_url).status_code == 403
    upload = SimpleUploadedFile("a.txt", b"hello", content_type="text/plain")
    assert client.post(team_url, {"file": upload}).status_code == 403
    assert client.post(team_url, {"delete": team_file.pk}).status_code == 403
    for other_file in (team_file, league_file):
        serve = url("cabinet:file", other_file)
        assert client.get(serve).status_code == 403
    assert CabinetFile.objects.filter(pk=team_file.pk).exists()
