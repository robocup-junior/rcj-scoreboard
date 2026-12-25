"""The Cabinet's league and team folders (documents/cabinet.py): browse, upload, download, delete."""

import pathlib

import pytest
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile

from core.tests.factories import (
    TeamFactory,
    TournamentFactory,
    make_rescue_league,
)
from documents.forms import CabinetFileUploadForm
from documents.models import CabinetFile
from documents.tests.factories import CabinetFileFactory, DocumentFactory
from tests.helpers import change, make_caller, url
from tests.world import module_world

pytestmark = pytest.mark.django_db


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _upload(name="handout.txt", content=b"hello world", content_type="text/plain"):
    return SimpleUploadedFile(name, content, content_type=content_type)


def test_a_cabinet_file_belongs_to_one_folder_of_its_own_tournament():
    tournament = TournamentFactory()
    league = make_rescue_league(tournament)
    team = TeamFactory(league=league)
    both = CabinetFile(
        tournament=tournament, league=league, team=team, file=_upload(), original_name="x.txt"
    )
    with pytest.raises(ValidationError):
        both.full_clean()
    foreign = CabinetFile(
        tournament=TournamentFactory(), league=league, file=_upload(), original_name="x.txt"
    )
    with pytest.raises(ValidationError):
        foreign.full_clean()


def build():
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    team = TeamFactory(league=league)
    return tournament, league, team


world = module_world(build)


def test_a_host_browses_uploads_downloads_and_deletes_cabinet_files(
    client, media_root, world, monkeypatch, django_capture_on_commit_callbacks
):
    tournament, league, team = world
    CabinetFileFactory(tournament=tournament, league=league)
    CabinetFileFactory(tournament=tournament, team=team)
    client.force_login(make_caller("host", tournament))

    resp = client.get(url("cabinet:browse", tournament))
    html = resp.content.decode()
    assert resp.status_code == 200
    assert league.abbrev in html
    assert team.name in html
    assert url("cabinet:league", league) in html
    assert url("cabinet:team", team) in html

    resp = client.post(url("cabinet:league", league), {"file": _upload()})
    assert resp.status_code in (302, 303)
    cabinet_file = CabinetFile.objects.get(
        tournament=tournament, league=league, original_name="handout.txt"
    )
    assert cabinet_file.content_type == "text/plain"
    assert cabinet_file.size == len(b"hello world")
    assert cabinet_file.team_id is None
    list_resp = client.get(url("cabinet:league", league))
    assert list_resp.status_code == 200
    assert b"handout.txt" in list_resp.content
    dl_resp = client.get(url("cabinet:file", cabinet_file))
    assert dl_resp.status_code == 200
    assert b"".join(dl_resp.streaming_content) == b"hello world"
    stored = cabinet_file.file.path
    assert (media_root / cabinet_file.file.name).exists()
    # Storage cleanup is deferred to transaction.on_commit; execute the
    # captured callbacks the way a real request commit would.
    with django_capture_on_commit_callbacks(execute=True):
        client.post(url("cabinet:league", league), {"delete": cabinet_file.pk})
    assert not CabinetFile.objects.filter(pk=cabinet_file.pk).exists()
    assert not pathlib.Path(stored).exists(), "deleting removes the file from storage"

    resp = client.post(url("cabinet:team", team), {"file": _upload(name="report.pdf")})
    assert resp.status_code in (302, 303)
    team_file = CabinetFile.objects.get(
        tournament=tournament, team=team, original_name="report.pdf"
    )
    assert team_file.league_id is None
    list_resp = client.get(url("cabinet:team", team))
    assert list_resp.status_code == 200
    assert b"report.pdf" in list_resp.content
    dl_resp = client.get(url("cabinet:file", team_file))
    assert dl_resp.status_code == 200
    assert b"".join(dl_resp.streaming_content) == b"hello world"
    del_resp = client.post(url("cabinet:team", team), {"delete": team_file.pk})
    assert del_resp.status_code in (302, 303)
    assert not CabinetFile.objects.filter(pk=team_file.pk).exists()

    count = CabinetFile.objects.count()
    with monkeypatch.context() as patch:
        patch.setattr(CabinetFileUploadForm, "MAX_FILE_BYTES", 5)
        resp = client.post(url("cabinet:league", league), {"file": _upload()}, follow=True)
    assert CabinetFile.objects.count() == count
    assert b"too large" in resp.content

    linked = CabinetFileFactory(tournament=tournament, league=league)
    item = DocumentFactory(league=league)
    item.linked_files.add(linked)
    page = client.post(url("cabinet:league", league), {"delete": linked.pk})
    assert page.status_code == 200 and item.name.encode() in page.content
    assert CabinetFile.objects.filter(pk=linked.pk).exists()
    done = client.post(url("cabinet:league", league), {"delete": linked.pk, "confirm": "1"})
    assert done.status_code == 302
    assert not CabinetFile.objects.filter(pk=linked.pk).exists()

    elsewhere = CabinetFileFactory(tournament=tournament, team=team)
    response = client.post(url("cabinet:league", league), {"delete": elsewhere.pk})
    assert response.status_code == 404
    assert CabinetFile.objects.filter(pk=elsewhere.pk).exists()

    change(tournament, is_archived=True)
    count = CabinetFile.objects.count()
    response = client.post(url("cabinet:league", league), {"file": _upload()})
    assert response.status_code == 423
    assert CabinetFile.objects.count() == count, "an archived tournament refuses cabinet writes"
