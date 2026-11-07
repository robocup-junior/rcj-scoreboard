"""P-M4: the Cabinet's Everyone folder (hosts) and sport folders (hosts and that sport's
committee); each sport's page lists only its own leagues."""

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from core.models import League, TournamentMembership
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory
from documents.models import CabinetFile
from documents.portal import get_or_create_team_profile
from documents.tests.factories import CabinetFileFactory
from rescue.tests.test_views import _member, _rescue_league, _staff

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _media(settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path


@pytest.fixture
def world():
    tournament = TournamentFactory(is_public=False)
    rescue = _rescue_league(tournament)
    soccer = LeagueFactory(tournament=tournament, abbrev="SOC", league_type=League.Type.SOCCER)
    return tournament, rescue, soccer


def _url(name, tournament, **kwargs):
    return reverse(name, kwargs={"slug": tournament.slug, **kwargs})


def _upload(client, url, name="a.txt"):
    return client.post(url, {"file": SimpleUploadedFile(name, b"hi", content_type="text/plain")})


def test_a_host_uploads_to_everyone_and_to_a_sport_folder(client, world):
    tournament, _rescue, _soccer = world
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))
    assert _upload(client, _url("rescue:cabinet_everyone", tournament)).status_code == 302
    assert (
        _upload(client, _url("rescue:cabinet_sport", tournament, sport="soccer")).status_code == 302
    )
    kinds = sorted(f.folder for f in CabinetFile.objects.all())
    assert kinds == ["everyone", "sport"]
    assert CabinetFile.objects.get(sport="soccer").league_id is None


def test_the_everyone_folder_is_hosts_only(client, world):
    tournament, _rescue, _soccer = world
    client.force_login(_staff(tournament, "soccer.committee"))
    assert client.get(_url("rescue:cabinet_everyone", tournament)).status_code == 403
    assert _upload(client, _url("rescue:cabinet_everyone", tournament)).status_code == 403
    assert not CabinetFile.objects.exists()


def test_a_sport_folder_is_for_that_sports_committee(client, world):
    tournament, _rescue, _soccer = world
    client.force_login(_staff(tournament, "soccer.committee"))
    assert client.get(_url("rescue:cabinet_sport", tournament, sport="soccer")).status_code == 200
    assert client.get(_url("rescue:cabinet_sport", tournament, sport="rescue")).status_code == 403
    assert client.get(_url("rescue:cabinet_sport", tournament, sport="nonsense")).status_code == 404


def test_each_sports_page_lists_only_its_own_leagues(client, world):
    tournament, rescue, soccer = world
    TeamFactory(league=rescue, name="Rescuers")
    TeamFactory(league=soccer, name="Kickers")
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))
    rescue_page = client.get(_url("rescue:cabinet_browse", tournament)).content.decode()
    soccer_page = client.get(_url("materials:cabinet_browse", tournament)).content.decode()
    assert "Rescuers" in rescue_page and "Kickers" not in rescue_page
    assert "Kickers" in soccer_page and "Rescuers" not in soccer_page
    for page in (rescue_page, soccer_page):
        assert "Everyone" in page


def test_a_committee_sees_only_its_sports_wider_folder(client, world):
    tournament, _rescue, _soccer = world
    client.force_login(_staff(tournament, "soccer.committee"))
    page = client.get(_url("materials:cabinet_browse", tournament)).content.decode()
    assert "All Soccer teams" in page and "Everyone" not in page


def test_a_team_downloads_everyone_and_its_sport_folder_but_not_another_sports(client, world):
    tournament, _rescue, soccer = world
    team = TeamFactory(league=soccer)
    token = get_or_create_team_profile(team).access_token
    everyone = CabinetFileFactory(tournament=tournament)
    mine = CabinetFileFactory(tournament=tournament, sport="soccer")
    other = CabinetFileFactory(tournament=tournament, sport="rescue")
    kwargs = {"team_pk": team.pk, "token": token}
    listing = client.get(_url("rescue:team_cabinet", tournament, **kwargs)).content.decode()
    assert everyone.original_name in listing and mine.original_name in listing
    assert other.original_name not in listing
    for file, status in ((everyone, 200), (mine, 200), (other, 404)):
        url = _url("rescue:team_cabinet_file", tournament, file_pk=file.pk, **kwargs)
        response = client.get(url)
        assert response.status_code == status
        if response.streaming:
            # Reading the file closes it inside the test client; an explicit close() would
            # fire request_finished outside it and drop the PostgreSQL connection.
            b"".join(response.streaming_content)
