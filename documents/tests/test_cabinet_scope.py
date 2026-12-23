"""The Cabinet's Everyone folder (hosts) and sport folders (hosts and that sport's
committee); each sport's page lists only its own leagues."""

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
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
from documents.tests.factories import item_kwargs, login_host, seed_item
from tests.world import module_world

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _media(settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path


def build():
    tournament = TournamentFactory(is_public=False)
    rescue = make_rescue_league(tournament)
    soccer = LeagueFactory(tournament=tournament, abbrev="SOC", league_type=League.Type.SOCCER)
    return tournament, rescue, soccer


world = module_world(build)


def _url(name, tournament, **kwargs):
    return reverse(name, kwargs={"slug": tournament.slug, **kwargs})


def _upload(client, url, name="a.txt"):
    return client.post(url, {"file": SimpleUploadedFile(name, b"hi", content_type="text/plain")})


def test_a_host_uploads_browses_and_filters_the_cabinet_and_a_committee_is_kept_out_of_everyone(
    client, world
):
    tournament, rescue, soccer = world
    client.force_login(add_staff(tournament, "soccer.committee"))
    assert client.get(_url("cabinet:everyone", tournament)).status_code == 403
    assert _upload(client, _url("cabinet:everyone", tournament)).status_code == 403
    assert not CabinetFile.objects.exists(), "the Everyone folder is hosts only"

    host = add_member(tournament, TournamentMembership.Role.HOST)
    client.force_login(host)
    assert _upload(client, _url("cabinet:everyone", tournament)).status_code == 302
    assert _upload(client, _url("cabinet:sport", tournament, sport="soccer")).status_code == 302
    assert CabinetFile.objects.filter(league=None, team=None, sport="").count() == 1
    assert CabinetFile.objects.get(sport="soccer").league_id is None

    url = _url("cabinet:browse", tournament)
    assert _url("cabinet:everyone", tournament) in client.get(url).content.decode()
    html = client.get(url + "?sport=soccer").content.decode()
    assert _url("cabinet:everyone", tournament) not in html, (
        "a sport cabinet has no Everyone folder"
    )
    assert _url("cabinet:sport", tournament, sport="soccer") in html and "SOC" in html

    TeamFactory(league=soccer, name="Alpha")
    TeamFactory(league=soccer, name="Beta")
    TeamFactory(league=rescue, name="RescueOne")
    TeamFactory(league=soccer, name="SoccerOne")
    html = client.get(url, {"q": "alp"}).content.decode()
    assert "Alpha" in html and "Beta" not in html and 'id="filter-q"' in html
    html = client.get(url, {"clear": 1}).content.decode()
    assert "RescueOne" in html and "SoccerOne" in html and "Leagues:" in html
    only_soccer = client.get(url, {"league": soccer.pk}).content.decode()
    assert "SoccerOne" in only_soccer and "RescueOne" not in only_soccer
    other = LeagueFactory(tournament=tournament, abbrev="SO2", league_type=League.Type.SOCCER)
    TeamFactory(league=other, name="SoccerTwo")
    both = client.get(url, {"league": [soccer.pk, other.pk]}).content.decode()
    assert "SoccerOne" in both and "SoccerTwo" in both and "RescueOne" not in both
    html = client.get(_url("cabinet:league", tournament, abbrev=soccer.abbrev)).content.decode()
    assert "Alpha" in html

    saved = Client()
    login_host(saved, tournament)
    saved.get(url, {"league": soccer.pk, "q": ""})
    restored = saved.get(url)
    html = restored.content.decode()
    assert "Showing your saved filter" in html
    assert "SoccerOne" in html and "RescueOne" not in html
    cleared = saved.get(restored.context["state"].clear_url).content.decode()
    assert "SoccerOne" in cleared and "RescueOne" in cleared
    assert "Showing your saved filter" not in saved.get(url).content.decode()

    per_sport = Client()
    login_host(per_sport, tournament)
    per_sport.get(url, {"sport": "soccer", "q": "soc"})
    rescue_page = per_sport.get(url, {"sport": "rescue"}).content.decode()
    assert "RescueOne" in rescue_page and "Showing your saved filter" not in rescue_page
    soccer_page = per_sport.get(url, {"sport": "soccer"}).content.decode()
    assert "Showing your saved filter" in soccer_page
    assert "You have a filter on this list" in soccer_page

    # What a host uploads to Everyone, a sport or a league folder is what "Attach file" lists.
    _upload(client, _url("cabinet:everyone", tournament), "all.txt")
    _upload(client, _url("cabinet:sport", tournament, sport="soccer"), "sport.txt")
    _upload(client, _url("cabinet:league", tournament, abbrev=soccer.abbrev), "league.txt")
    config, _ = seed_item(soccer, "tdp")
    folders = {
        f["key"]: sorted(x["name"] for x in f["files"])
        for f in client.get(
            _url("documents:files", tournament, **item_kwargs(soccer, config))
        ).json()["folders"]
    }
    assert folders == {
        "league": ["league.txt"],
        "sport": ["a.txt", "sport.txt"],
        "everyone": ["a.txt", "all.txt"],
    }
