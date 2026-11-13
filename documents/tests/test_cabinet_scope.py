"""P-M4: the Cabinet's Everyone folder (hosts) and sport folders (hosts and that sport's
committee); each sport's page lists only its own leagues."""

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
from documents.tests.factories import item_kwargs, seed_item

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _media(settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path


@pytest.fixture
def world():
    tournament = TournamentFactory(is_public=False)
    rescue = make_rescue_league(tournament)
    soccer = LeagueFactory(tournament=tournament, abbrev="SOC", league_type=League.Type.SOCCER)
    return tournament, rescue, soccer


def _url(name, tournament, **kwargs):
    return reverse(name, kwargs={"slug": tournament.slug, **kwargs})


def _upload(client, url, name="a.txt"):
    return client.post(url, {"file": SimpleUploadedFile(name, b"hi", content_type="text/plain")})


def test_a_host_uploads_to_everyone_and_to_a_sport_folder(client, world):
    tournament, _rescue, _soccer = world
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))
    assert _upload(client, _url("cabinet:everyone", tournament)).status_code == 302
    assert _upload(client, _url("cabinet:sport", tournament, sport="soccer")).status_code == 302
    assert CabinetFile.objects.filter(league=None, team=None, sport="").count() == 1
    assert CabinetFile.objects.get(sport="soccer").league_id is None


def test_the_everyone_folder_is_hosts_only(client, world):
    tournament, _rescue, _soccer = world
    client.force_login(add_staff(tournament, "soccer.committee"))
    assert client.get(_url("cabinet:everyone", tournament)).status_code == 403
    assert _upload(client, _url("cabinet:everyone", tournament)).status_code == 403
    assert not CabinetFile.objects.exists()


def test_a_sport_cabinet_has_no_everyone_folder_and_the_tournament_one_does(client, world):
    tournament, _rescue, _soccer = world
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))
    url = _url("cabinet:browse", tournament)
    assert _url("cabinet:everyone", tournament) in client.get(url).content.decode()
    html = client.get(url + "?sport=soccer").content.decode()
    assert _url("cabinet:everyone", tournament) not in html
    assert _url("cabinet:sport", tournament, sport="soccer") in html and "SOC" in html


def test_the_team_folders_filter_by_name(client, world):
    tournament, _rescue, soccer = world
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))
    TeamFactory(league=soccer, name="Alpha")
    TeamFactory(league=soccer, name="Beta")
    html = client.get(_url("cabinet:browse", tournament), {"q": "alp"}).content.decode()
    assert "Alpha" in html and "Beta" not in html and 'id="filter-q"' in html


def test_the_team_folders_filter_by_sport_heading_and_by_league(client, world):
    tournament, rescue, soccer = world
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))
    TeamFactory(league=rescue, name="RescueOne")
    TeamFactory(league=soccer, name="SoccerOne")
    url = _url("cabinet:browse", tournament)
    html = client.get(url).content.decode()
    assert "RescueOne" in html and "SoccerOne" in html and "Leagues:" in html
    only_soccer = client.get(url, {"league": soccer.pk}).content.decode()
    assert "SoccerOne" in only_soccer and "RescueOne" not in only_soccer
    other = LeagueFactory(tournament=tournament, abbrev="SO2", league_type=League.Type.SOCCER)
    TeamFactory(league=other, name="SoccerTwo")
    both = client.get(url, {"league": [soccer.pk, other.pk]}).content.decode()
    assert "SoccerOne" in both and "SoccerTwo" in both and "RescueOne" not in both


def test_the_team_folder_filter_is_saved_restored_and_cleared(client, world):
    tournament, rescue, soccer = world
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))
    TeamFactory(league=rescue, name="RescueOne")
    TeamFactory(league=soccer, name="SoccerOne")
    url = _url("cabinet:browse", tournament)
    client.get(url, {"league": soccer.pk, "q": ""})

    restored = client.get(url)

    html = restored.content.decode()
    assert "Showing your saved filter" in html
    assert "SoccerOne" in html and "RescueOne" not in html
    cleared = client.get(restored.context["state"].clear_url).content.decode()
    assert "SoccerOne" in cleared and "RescueOne" in cleared
    assert "Showing your saved filter" not in client.get(url).content.decode()


def test_the_cabinet_filter_is_kept_per_sport_and_shows_the_dot_in_the_sidebar(client, world):
    tournament, rescue, soccer = world
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))
    TeamFactory(league=rescue, name="RescueOne")
    TeamFactory(league=soccer, name="SoccerOne")
    url = _url("cabinet:browse", tournament)
    client.get(url, {"sport": "soccer", "q": "soc"})

    other = client.get(url, {"sport": "rescue"}).content.decode()
    assert "RescueOne" in other and "Showing your saved filter" not in other
    soccer_page = client.get(url, {"sport": "soccer"}).content.decode()
    assert "Showing your saved filter" in soccer_page
    assert "You have a filter on this list" in soccer_page


def test_a_league_folder_lists_its_teams(client, world):
    tournament, _rescue, soccer = world
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))
    TeamFactory(league=soccer, name="Alpha")
    html = client.get(_url("cabinet:league", tournament, abbrev=soccer.abbrev)).content.decode()
    assert "Alpha" in html


def test_the_sport_folders_are_in_the_description_pickers_scope(client, world):
    """What a host uploads to Everyone, a sport or a league folder is what "Attach file" lists."""
    tournament, _rescue, soccer = world
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))
    _upload(client, _url("cabinet:everyone", tournament), "all.txt")
    _upload(client, _url("cabinet:sport", tournament, sport="soccer"), "sport.txt")
    _upload(client, _url("cabinet:league", tournament, abbrev=soccer.abbrev), "league.txt")
    config, _ = seed_item(soccer, "tdp")

    folders = {
        f["key"]: [x["name"] for x in f["files"]]
        for f in client.get(
            _url("documents:files", tournament, **item_kwargs(soccer, config))
        ).json()["folders"]
    }

    assert folders == {"league": ["league.txt"], "sport": ["sport.txt"], "everyone": ["all.txt"]}
