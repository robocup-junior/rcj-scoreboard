"""P-M5: the item description with attached Cabinet files, the picker, and the backlinks."""

import json

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from core.models import TournamentMembership
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory, UserFactory
from documents.hub import ensure_material
from documents.models import CabinetFile
from documents.portal import get_or_create_team_profile
from documents.tests.factories import CabinetFileFactory

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _media(settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path


@pytest.fixture
def tournament():
    return TournamentFactory()


@pytest.fixture
def league(tournament):
    return LeagueFactory(tournament=tournament, abbrev="SOC", league_type="soccer")


@pytest.fixture
def host(client, tournament):
    user = UserFactory()
    TournamentMembership.objects.create(user=user, tournament=tournament, role="host")
    client.force_login(user)
    return user


def _item_kwargs(league, config):
    return {"slug": league.tournament.slug, "abbrev": league.abbrev, "pk": config.pk}


def _save(client, league, config, description):
    data = {
        "name": config.name,
        "description": description,
        "requirement": "required",
        "hand_in": "form",
        "formats": "",
        "late_policy": "accept_late",
        "late_penalty_percent": "0",
        "blocks_json": json.dumps(config.blocks),
        "blocks_editor": "json",
        "scoring_max_points": "7",
        "scoring_bonus_points": "0",
    }
    return client.post(reverse("materials:config", kwargs=_item_kwargs(league, config)), data)


def test_saving_rebuilds_the_linked_files_from_the_description(client, tournament, league, host):
    config, _ = ensure_material(league, "tdp")
    mine = CabinetFileFactory(tournament=tournament, league=league)
    everyone = CabinetFileFactory(tournament=tournament)
    other_league = LeagueFactory(tournament=tournament, abbrev="OTH", league_type="soccer")
    foreign = CabinetFileFactory(tournament=tournament, league=other_league)
    description = (
        "".join(
            f'<p><a href="/cabinet-file/{f.pk}/">file {f.pk}</a></p>'
            for f in (mine, everyone, foreign)
        )
        + "<script>alert(1)</script>"
    )
    assert _save(client, league, config, description).status_code == 302
    config.refresh_from_db()
    assert set(config.linked_files.values_list("pk", flat=True)) == {mine.pk, everyone.pk}
    assert "<script>" not in config.description
    _save(client, league, config, f'<a href="/cabinet-file/{mine.pk}/">x</a>')
    assert list(config.linked_files.values_list("pk", flat=True)) == [mine.pk]


def test_the_team_page_links_attached_files_through_its_token(client, tournament, league):
    config, _ = ensure_material(league, "tdp")
    cabinet_file = CabinetFileFactory(tournament=tournament, league=league)
    config.description = f'<p>Read <a href="/cabinet-file/{cabinet_file.pk}/">the rules</a></p>'
    config.save()
    team = TeamFactory(league=league)
    token = get_or_create_team_profile(team).access_token
    url = reverse(
        "materials:team_material",
        kwargs={"slug": tournament.slug, "team_pk": team.pk, "token": token, "item": config.pk},
    )
    html = client.get(url).content.decode()
    download = reverse(
        "rescue:team_cabinet_file",
        kwargs={
            "slug": tournament.slug,
            "team_pk": team.pk,
            "token": token,
            "file_pk": cabinet_file.pk,
        },
    )
    assert f'href="{download}"' in html and "/cabinet-file/" not in html
    downloaded = client.get(download)
    assert downloaded.status_code == 200
    downloaded.close()
    # the description comes before the questions (name, deadline, description, upload box)
    assert html.index("the rules") < html.index("<form")


def test_the_picker_lists_the_scope_and_uploads_into_a_folder(client, tournament, league, host):
    config, _ = ensure_material(league, "tdp")
    CabinetFileFactory(tournament=tournament, league=league, original_name="mine.txt")
    CabinetFileFactory(tournament=tournament, original_name="all.txt")
    CabinetFileFactory(tournament=tournament, sport="rescue", original_name="rescue-only.txt")
    url = reverse("materials:item_files", kwargs=_item_kwargs(league, config))
    folders = {f["key"]: f for f in client.get(url).json()["folders"]}
    assert [f["name"] for f in folders["league"]["files"]] == ["mine.txt"]
    assert [f["name"] for f in folders["everyone"]["files"]] == ["all.txt"]
    assert folders["sport"]["files"] == [] and all(f["can_upload"] for f in folders.values())
    upload = SimpleUploadedFile("new.pdf", b"%PDF-1.4 x", content_type="application/pdf")
    response = client.post(url, {"folder": "sport", "file": upload})
    assert response.status_code == 200
    row = CabinetFile.objects.get(pk=response.json()["id"])
    assert row.sport == "soccer" and row.league_id is None
    assert client.post(url, {"folder": "nonsense"}).status_code == 400


def test_deleting_a_linked_file_asks_first_and_names_the_items(client, tournament, league, host):
    config, _ = ensure_material(league, "tdp")
    cabinet_file = CabinetFileFactory(tournament=tournament, league=league)
    config.description = f'<a href="/cabinet-file/{cabinet_file.pk}/">x</a>'
    config.save()
    config.linked_files.add(cabinet_file)
    folder = reverse("rescue:cabinet_league", kwargs={"slug": tournament.slug, "abbrev": "SOC"})
    page = client.get(folder).content.decode()
    assert "Team description paper" in page  # the backlink
    asked = client.post(folder, {"delete": cabinet_file.pk})
    assert asked.status_code == 200 and "alert-danger" in asked.content.decode()
    assert "Team description paper" in asked.content.decode()
    assert CabinetFile.objects.filter(pk=cabinet_file.pk).exists()
    assert client.post(folder, {"delete": cabinet_file.pk, "confirm": "1"}).status_code == 302
    assert not CabinetFile.objects.filter(pk=cabinet_file.pk).exists()


def test_the_teams_cabinet_list_says_which_items_use_a_file(client, tournament, league):
    config, _ = ensure_material(league, "poster")
    cabinet_file = CabinetFileFactory(tournament=tournament, league=league)
    config.linked_files.add(cabinet_file)
    team = TeamFactory(league=league)
    token = get_or_create_team_profile(team).access_token
    url = reverse(
        "rescue:team_cabinet",
        kwargs={"slug": tournament.slug, "team_pk": team.pk, "token": token},
    )
    assert "Poster" in client.get(url).content.decode()


def test_no_native_confirm_in_the_materials_templates():
    """P-M8: the "Reload the 2026 rubric" confirmation is an in-page dialog."""
    import pathlib

    root = pathlib.Path(__file__).resolve().parents[2] / "templates"
    pages = [*root.joinpath("materials").glob("*.html"), root / "rescue" / "document_config.html"]
    assert pages and not [p.name for p in pages if "confirm(" in p.read_text()]


def test_the_reload_button_opens_a_dialog_that_says_what_it_replaces(
    client, tournament, league, host
):
    config, _ = ensure_material(league, "tdp")
    html = client.get(
        reverse("materials:config", kwargs=_item_kwargs(league, config))
    ).content.decode()
    assert "<dialog" in html and "Replaced:" in html and "Kept:" in html
