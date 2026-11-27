"""A sport committee manages the Cabinet of its own sport only; hosts see all.

The committee tests run once per sport (``side``): its folders and the refusal of the other
sport's."""

from types import SimpleNamespace

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from core.models import League, TournamentMembership
from core.tests.factories import (
    LeagueFactory,
    TeamFactory,
    TournamentFactory,
    add_member,
    add_staff,
    make_rescue_league,
)
from documents.models import CabinetFile
from documents.tests.factories import CabinetFileFactory

pytestmark = pytest.mark.django_db


@pytest.fixture
def world():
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


@pytest.fixture(params=["rescue", "soccer"])
def side(request, world):
    """The sport under test and the other one."""
    sport = request.param
    other = "soccer" if sport == "rescue" else "rescue"
    return SimpleNamespace(
        sport=sport,
        other_sport=other,
        committee=add_staff(world["tournament"], f"{sport}.committee"),
        league=world[sport],
        team=world[f"{sport}_team"],
        other_league=world[other],
        other_team=world[f"{other}_team"],
    )


def _kw(world, **extra):
    return {"slug": world["tournament"].slug, **extra}


def _host(world):
    return add_member(world["tournament"], TournamentMembership.Role.HOST)


def test_roles_without_cabinet_access_are_refused(client, world):
    client.force_login(add_staff(world["tournament"], "rescue.judge"))
    assert client.get(reverse("cabinet:browse", kwargs=_kw(world))).status_code == 403


def test_committee_browses_only_its_sports_folders(client, world, side):
    client.force_login(side.committee)
    browse = reverse("cabinet:browse", kwargs=_kw(world))

    page = client.get(browse)

    assert page.status_code == 200
    html = page.content.decode()
    assert side.team.name in html
    assert side.other_team.name not in html
    assert {lg.abbrev for lg in page.context_data["leagues"]} == {side.league.abbrev}
    assert reverse("cabinet:league", kwargs=_kw(world, abbrev=side.league.abbrev)) in html
    other_league = reverse("cabinet:league", kwargs=_kw(world, abbrev=side.other_league.abbrev))
    assert other_league not in html
    filtered = client.get(f"{browse}?sport={side.sport}").content.decode()
    assert side.team.name in filtered and side.other_team.name not in filtered


def test_a_committee_sees_only_its_sports_wider_folder(client, world, side):
    client.force_login(side.committee)
    page = client.get(
        reverse("cabinet:browse", kwargs=_kw(world)) + f"?sport={side.sport}"
    ).content.decode()
    everyone = reverse("cabinet:everyone", kwargs=_kw(world))  # the sidebar's People has "Everyone"
    assert f"All {side.sport.title()} teams" in page and everyone not in page


def test_a_sport_folder_is_for_that_sports_committee(client, world, side):
    client.force_login(side.committee)
    own = reverse("cabinet:sport", kwargs=_kw(world, sport=side.sport))
    other = reverse("cabinet:sport", kwargs=_kw(world, sport=side.other_sport))
    assert client.get(own).status_code == 200
    assert client.get(other).status_code == 403
    assert (
        client.get(reverse("cabinet:sport", kwargs=_kw(world, sport="nonsense"))).status_code == 404
    )


def test_host_browses_every_cabinet_folder(client, world):
    client.force_login(_host(world))
    browse = reverse("cabinet:browse", kwargs=_kw(world))

    everything = client.get(browse).content.decode()
    assert "RescueTeam" in everything and "SoccerTeam" in everything  # no sport: every league
    rescue = client.get(browse + "?sport=rescue").content.decode()
    soccer = client.get(browse + "?sport=soccer").content.decode()

    assert "RescueTeam" in rescue
    assert "SoccerTeam" not in rescue  # each sport's page lists its own teams (N125)
    assert "SoccerTeam" in soccer and "RescueTeam" not in soccer
    everyone = reverse("cabinet:everyone", kwargs=_kw(world))  # the sidebar's People has "Everyone"
    assert everyone in everything and not any(everyone in page for page in (rescue, soccer))


def test_committee_uses_its_sports_folders(client, world, side, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    tournament = world["tournament"]
    client.force_login(side.committee)
    url = reverse("cabinet:league", kwargs=_kw(world, abbrev=side.league.abbrev))
    assert client.get(url).status_code == 200

    upload = SimpleUploadedFile("a.txt", b"hello", content_type="text/plain")
    assert client.post(url, {"file": upload}).status_code == 302
    cabinet_file = CabinetFile.objects.get(league=side.league)
    serve = reverse("cabinet:file", kwargs=_kw(world, file_pk=cabinet_file.pk))
    served = client.get(serve)
    assert served.status_code == 200
    assert b"".join(served.streaming_content) == b"hello"
    assert client.post(url, {"delete": cabinet_file.pk}).status_code == 302
    assert not CabinetFile.objects.filter(tournament=tournament).exists()


def test_committee_cannot_open_the_other_sports_cabinet_folders(
    client, world, side, settings, tmp_path
):
    settings.MEDIA_ROOT = tmp_path
    tournament = world["tournament"]
    team_file = CabinetFileFactory(tournament=tournament, team=side.other_team)
    league_file = CabinetFileFactory(tournament=tournament, league=side.other_league)
    client.force_login(side.committee)
    team_url = reverse("cabinet:team", kwargs=_kw(world, team_pk=side.other_team.pk))
    league_url = reverse("cabinet:league", kwargs=_kw(world, abbrev=side.other_league.abbrev))

    assert client.get(team_url).status_code == 403
    assert client.get(league_url).status_code == 403
    upload = SimpleUploadedFile("a.txt", b"hello", content_type="text/plain")
    assert client.post(team_url, {"file": upload}).status_code == 403
    assert client.post(team_url, {"delete": team_file.pk}).status_code == 403
    for cabinet_file in (team_file, league_file):
        serve = reverse("cabinet:file", kwargs=_kw(world, file_pk=cabinet_file.pk))
        assert client.get(serve).status_code == 403
    assert CabinetFile.objects.filter(pk=team_file.pk).exists()


def test_host_opens_soccer_cabinet_folder(client, world):
    client.force_login(_host(world))
    url = reverse("cabinet:team", kwargs=_kw(world, team_pk=world["soccer_team"].pk))
    assert client.get(url).status_code == 200


def test_soccer_committee_cannot_open_rescue_sport_folder(client, world):
    client.force_login(add_staff(world["tournament"], "soccer.committee"))
    rescue = reverse("cabinet:sport", kwargs=_kw(world, sport="rescue"))
    soccer = reverse("cabinet:sport", kwargs=_kw(world, sport="soccer"))
    upload = SimpleUploadedFile("a.txt", b"hello", content_type="text/plain")

    assert client.get(rescue).status_code == 403
    assert client.post(rescue, {"file": upload}).status_code == 403
    assert client.get(soccer).status_code == 200
    assert not CabinetFile.objects.exists()


def test_the_sidebar_offers_the_committee_its_sports_cabinet(client, world, side):
    client.force_login(side.committee)
    html = client.get(reverse(f"{side.sport}:landing", kwargs=_kw(world))).content.decode()
    assert reverse("cabinet:browse", kwargs=_kw(world)) + f"?sport={side.sport}" in html
    assert f"?sport={side.other_sport}" not in html


def test_the_sidebar_offers_hosts_the_tournament_cabinet(client, world):
    client.force_login(_host(world))
    html = client.get(reverse("tournament:dashboard", kwargs=_kw(world))).content.decode()
    assert f'href="{reverse("cabinet:browse", kwargs=_kw(world))}"' in html
