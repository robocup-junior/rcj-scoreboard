"""The Cabinet's Everyone folder (hosts) and sport folders (hosts and that sport's
committee); each sport's page lists only its own leagues."""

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
from documents.tests.factories import seed_item
from tests.helpers import make_caller, url
from tests.world import module_world

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("media_root")]


def build():
    tournament = TournamentFactory(is_public=False)
    rescue = make_rescue_league(tournament)
    soccer = LeagueFactory(tournament=tournament, abbrev="SOC", league_type=League.Type.SOCCER)
    return tournament, rescue, soccer


world = module_world(build)


def _upload(client, url, name="a.txt"):
    return client.post(url, {"file": SimpleUploadedFile(name, b"hi", content_type="text/plain")})


def test_a_host_uploads_browses_and_filters_the_cabinet_and_a_committee_is_kept_out_of_everyone(
    client, world
):
    tournament, rescue, soccer = world
    client.force_login(make_caller("soccer.committee", tournament))
    assert client.get(url("cabinet:everyone", tournament)).status_code == 403
    assert _upload(client, url("cabinet:everyone", tournament)).status_code == 403
    assert not CabinetFile.objects.exists(), "the Everyone folder is hosts only"

    host = make_caller("host", tournament)
    client.force_login(host)
    assert _upload(client, url("cabinet:everyone", tournament)).status_code == 302
    assert _upload(client, url("cabinet:sport", tournament, sport="soccer")).status_code == 302
    assert CabinetFile.objects.filter(league=None, team=None, sport="").count() == 1
    assert CabinetFile.objects.get(sport="soccer").league_id is None

    page_url = url("cabinet:browse", tournament)
    assert url("cabinet:everyone", tournament) in client.get(page_url).content.decode()
    html = client.get(page_url + "?sport=soccer").content.decode()
    assert url("cabinet:everyone", tournament) not in html, "a sport cabinet has no Everyone folder"
    assert url("cabinet:sport", tournament, sport="soccer") in html and "SOC" in html

    TeamFactory(league=soccer, name="Alpha")
    TeamFactory(league=soccer, name="Beta")
    TeamFactory(league=rescue, name="RescueOne")
    TeamFactory(league=soccer, name="SoccerOne")
    sport_page = client.get(page_url, {"sport": "soccer"}).content.decode()
    assert "SoccerOne" in sport_page and "RescueOne" not in sport_page
    html = client.get(page_url, {"q": "alp"}).content.decode()
    assert "Alpha" in html and "Beta" not in html and 'id="filter-q"' in html
    html = client.get(page_url, {"clear": 1}).content.decode()
    assert "RescueOne" in html and "SoccerOne" in html and "Leagues:" in html
    only_soccer = client.get(page_url, {"league": soccer.pk}).content.decode()
    assert "SoccerOne" in only_soccer and "RescueOne" not in only_soccer
    html = client.get(url("cabinet:league", soccer)).content.decode()
    assert "Alpha" in html

    # What a host uploads to Everyone, a sport or a league folder is what "Attach file" lists.
    _upload(client, url("cabinet:everyone", tournament), "all.txt")
    _upload(client, url("cabinet:sport", tournament, sport="soccer"), "sport.txt")
    _upload(client, url("cabinet:league", soccer), "league.txt")
    config, _ = seed_item(soccer, "tdp")
    folders = {
        f["key"]: sorted(x["name"] for x in f["files"])
        for f in client.get(url("documents:files", config)).json()["folders"]
    }
    assert folders == {
        "league": ["league.txt"],
        "sport": ["a.txt", "sport.txt"],
        "everyone": ["a.txt", "all.txt"],
    }
