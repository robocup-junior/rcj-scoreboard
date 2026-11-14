"""P-M5: the item description with attached Cabinet files and the picker."""

import json

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from core.tests.factories import LeagueFactory
from documents.models import CabinetFile
from documents.tests.factories import CabinetFileFactory, item_kwargs, seed_item

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _media(settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path


def _save(client, league, config, description):
    data = {
        "name": config.name,
        "description": description,
        "requirement": "required",
        "hand_in": "form",
        "formats": "",
        "late_policy": "accept_late",
        "late_penalty_percent": "0",
        "score_mode": config.score_mode,
        "blocks_json": json.dumps(config.blocks),
        "blocks_editor": "json",
        "scoring_max_points": "7",
        "scoring_bonus_points": "0",
    }
    return client.post(reverse("documents:settings", kwargs=item_kwargs(league, config)), data)


def test_saving_rebuilds_the_linked_files_from_the_description(client, tournament, league, host):
    config, _ = seed_item(league, "tdp")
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


def test_the_picker_lists_the_scope_and_uploads_into_a_folder(client, tournament, league, host):
    config, _ = seed_item(league, "tdp")
    CabinetFileFactory(tournament=tournament, league=league, original_name="mine.txt")
    CabinetFileFactory(tournament=tournament, original_name="all.txt")
    CabinetFileFactory(tournament=tournament, sport="rescue", original_name="rescue-only.txt")
    url = reverse("documents:files", kwargs=item_kwargs(league, config))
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


def test_the_reload_button_opens_a_dialog_that_says_what_it_replaces(
    client, tournament, league, host
):
    config, _ = seed_item(league, "tdp")
    html = client.get(
        reverse("documents:settings", kwargs=item_kwargs(league, config))
    ).content.decode()
    assert "<dialog" in html and "Replaced:" in html and "Kept:" in html
