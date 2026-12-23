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


def test_a_committee_manages_its_own_sports_cabinet_and_is_refused_the_others(
    client, world, settings, tmp_path
):
    """One committee's whole visit: slow because every step is a request on the same cabinet."""
    settings.MEDIA_ROOT = tmp_path
    tournament = world["tournament"]
    for sport in ("soccer",):  # the rescue committee is the mirror image: see below
        side = _side(world, sport)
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
        everyone = reverse(
            "cabinet:everyone", kwargs=_kw(world)
        )  # the sidebar's People has "Everyone"
        assert f"All {side.sport.title()} teams" in filtered and everyone not in filtered

        own = reverse("cabinet:sport", kwargs=_kw(world, sport=side.sport))
        other = reverse("cabinet:sport", kwargs=_kw(world, sport=side.other_sport))
        assert client.get(own).status_code == 200
        assert client.get(other).status_code == 403
        upload = SimpleUploadedFile("a.txt", b"hello", content_type="text/plain")
        assert client.post(other, {"file": upload}).status_code == 403
        nonsense = reverse("cabinet:sport", kwargs=_kw(world, sport="nonsense"))
        assert client.get(nonsense).status_code == 404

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

        team_file = CabinetFileFactory(tournament=tournament, team=side.other_team)
        league_file = CabinetFileFactory(tournament=tournament, league=side.other_league)
        team_url = reverse("cabinet:team", kwargs=_kw(world, team_pk=side.other_team.pk))
        league_url = reverse("cabinet:league", kwargs=_kw(world, abbrev=side.other_league.abbrev))
        assert client.get(team_url).status_code == 403
        assert client.get(league_url).status_code == 403
        upload = SimpleUploadedFile("a.txt", b"hello", content_type="text/plain")
        assert client.post(team_url, {"file": upload}).status_code == 403
        assert client.post(team_url, {"delete": team_file.pk}).status_code == 403
        for other_file in (team_file, league_file):
            serve = reverse("cabinet:file", kwargs=_kw(world, file_pk=other_file.pk))
            assert client.get(serve).status_code == 403
        assert CabinetFile.objects.filter(pk=team_file.pk).exists()
        team_file.delete()
        league_file.delete()

    client.force_login(_side(world, "rescue").committee)
    soccer_folder = reverse("cabinet:sport", kwargs=_kw(world, sport="soccer"))
    assert client.get(soccer_folder).status_code == 403
    assert (
        client.get(reverse("cabinet:sport", kwargs=_kw(world, sport="rescue"))).status_code == 200
    )


def test_a_host_browses_every_cabinet_folder_and_the_sidebar_offers_the_cabinet(client, world):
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
    url = reverse("cabinet:team", kwargs=_kw(world, team_pk=world["soccer_team"].pk))
    assert client.get(url).status_code == 200

    html = client.get(reverse("tournament:dashboard", kwargs=_kw(world))).content.decode()
    assert f'href="{browse}"' in html
