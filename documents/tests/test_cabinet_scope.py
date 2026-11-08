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
from documents.tests.factories import CabinetFileFactory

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
    kinds = sorted(f.folder for f in CabinetFile.objects.all())
    assert kinds == ["everyone", "sport"]
    assert CabinetFile.objects.get(sport="soccer").league_id is None


def test_the_everyone_folder_is_hosts_only(client, world):
    tournament, _rescue, _soccer = world
    client.force_login(add_staff(tournament, "soccer.committee"))
    assert client.get(_url("cabinet:everyone", tournament)).status_code == 403
    assert _upload(client, _url("cabinet:everyone", tournament)).status_code == 403
    assert not CabinetFile.objects.exists()


def test_a_team_downloads_everyone_and_its_sport_folder_but_not_another_sports(client, world):
    tournament, _rescue, soccer = world
    team = TeamFactory(league=soccer)
    token = team.portal.access_token
    everyone = CabinetFileFactory(tournament=tournament)
    mine = CabinetFileFactory(tournament=tournament, sport="soccer")
    other = CabinetFileFactory(tournament=tournament, sport="rescue")
    kwargs = {"team_pk": team.pk, "token": token}
    listing = client.get(_url("portal:cabinet", tournament, **kwargs)).content.decode()
    assert everyone.original_name in listing and mine.original_name in listing
    assert other.original_name not in listing
    for file, status in ((everyone, 200), (mine, 200), (other, 404)):
        url = _url("portal:cabinet_file", tournament, file_pk=file.pk, **kwargs)
        response = client.get(url)
        assert response.status_code == status
        if response.streaming:
            # Reading the file closes it inside the test client; an explicit close() would
            # fire request_finished outside it and drop the PostgreSQL connection.
            b"".join(response.streaming_content)


def test_a_sport_cabinet_has_no_everyone_folder_and_the_tournament_one_does(client, world):
    tournament, _rescue, _soccer = world
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))
    url = _url("cabinet:browse", tournament)
    assert _url("cabinet:everyone", tournament) in client.get(url).content.decode()
    html = client.get(url + "?sport=soccer").content.decode()
    assert _url("cabinet:everyone", tournament) not in html
    assert _url("cabinet:sport", tournament, sport="soccer") in html and "SOC" in html


def test_the_team_folders_filter_by_name_and_carry_no_portal_link(client, world):
    tournament, _rescue, soccer = world
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))
    TeamFactory(league=soccer, name="Alpha")
    TeamFactory(league=soccer, name="Beta")
    html = client.get(_url("cabinet:browse", tournament), {"q": "alp"}).content.decode()
    assert "Alpha" in html and "Beta" not in html and 'id="filter-q"' in html
    assert "data-portal-link" not in html and "Regenerate link" not in html


def test_a_team_folder_shows_the_portal_link_as_text_with_copy_and_regenerate(client, world):
    tournament, _rescue, soccer = world
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))
    team = TeamFactory(league=soccer)
    token = team.portal.access_token
    html = client.get(_url("cabinet:team", tournament, team_pk=team.pk)).content.decode()
    assert f"/{token}" in html and "data-portal-link" not in html
    assert "Copy link" in html and "Regenerate link" in html


def test_a_league_folder_lists_its_teams_with_the_link_as_text_and_the_buttons_apart(client, world):
    tournament, _rescue, soccer = world
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))
    team = TeamFactory(league=soccer, name="Alpha")
    html = client.get(_url("cabinet:league", tournament, abbrev=soccer.abbrev)).content.decode()
    assert "<th>Portal link</th>" in html and "Alpha" in html
    assert f"/{team.portal.access_token}" in html and "data-portal-link" not in html
    assert "Copy portal link" in html and "Regenerate link" in html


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
    assert 'data-group="all"' in html  # the sport heading ticks all its leagues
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
