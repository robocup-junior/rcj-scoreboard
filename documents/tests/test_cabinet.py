"""The Cabinet's league and team folders (documents/cabinet.py): browse, upload, download, delete."""

import pathlib

import pytest
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from core.models import TournamentMembership
from core.tests.factories import (
    TeamFactory,
    TournamentFactory,
    add_member,
    make_rescue_league,
)
from documents.forms import CabinetFileUploadForm
from documents.models import CabinetFile
from documents.tests.factories import CabinetFileFactory, DocumentFactory
from tests.world import module_world

pytestmark = pytest.mark.django_db


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _upload(name="handout.txt", content=b"hello world", content_type="text/plain"):
    return SimpleUploadedFile(name, content, content_type=content_type)


def _browse_url(tournament):
    return reverse("cabinet:browse", kwargs={"slug": tournament.slug})


def _folder_league_url(tournament, league):
    return reverse("cabinet:league", kwargs={"slug": tournament.slug, "abbrev": league.abbrev})


def _folder_team_url(tournament, team):
    return reverse("cabinet:team", kwargs={"slug": tournament.slug, "team_pk": team.pk})


def _serve_url(tournament, cabinet_file):
    return reverse("cabinet:file", kwargs={"slug": tournament.slug, "file_pk": cabinet_file.pk})


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _upload(name="handout.txt", content=b"hello world", content_type="text/plain"):
    return SimpleUploadedFile(name, content, content_type=content_type)


def _browse_url(tournament):
    return reverse("cabinet:browse", kwargs={"slug": tournament.slug})


def _folder_league_url(tournament, league):
    return reverse("cabinet:league", kwargs={"slug": tournament.slug, "abbrev": league.abbrev})


def _folder_team_url(tournament, team):
    return reverse("cabinet:team", kwargs={"slug": tournament.slug, "team_pk": team.pk})


def _serve_url(tournament, cabinet_file):
    return reverse("cabinet:file", kwargs={"slug": tournament.slug, "file_pk": cabinet_file.pk})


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
    client, settings, tmp_path, world, monkeypatch, django_capture_on_commit_callbacks
):
    settings.MEDIA_ROOT = tmp_path
    tournament, league, team = world
    CabinetFileFactory(tournament=tournament, league=league)
    CabinetFileFactory(tournament=tournament, team=team)
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))

    resp = client.get(_browse_url(tournament))
    html = resp.content.decode()
    assert resp.status_code == 200
    assert league.abbrev in html
    assert team.name in html
    assert _folder_league_url(tournament, league) in html
    assert _folder_team_url(tournament, team) in html

    resp = client.post(_folder_league_url(tournament, league), {"file": _upload()})
    assert resp.status_code in (302, 303)
    cabinet_file = CabinetFile.objects.get(
        tournament=tournament, league=league, original_name="handout.txt"
    )
    assert cabinet_file.content_type == "text/plain"
    assert cabinet_file.size == len(b"hello world")
    assert cabinet_file.team_id is None
    list_resp = client.get(_folder_league_url(tournament, league))
    assert list_resp.status_code == 200
    assert b"handout.txt" in list_resp.content
    dl_resp = client.get(_serve_url(tournament, cabinet_file))
    assert dl_resp.status_code == 200
    assert b"".join(dl_resp.streaming_content) == b"hello world"
    stored = cabinet_file.file.path
    assert (tmp_path / cabinet_file.file.name).exists()
    # Storage cleanup is deferred to transaction.on_commit; execute the
    # captured callbacks the way a real request commit would.
    with django_capture_on_commit_callbacks(execute=True):
        client.post(_folder_league_url(tournament, league), {"delete": cabinet_file.pk})
    assert not CabinetFile.objects.filter(pk=cabinet_file.pk).exists()
    assert not pathlib.Path(stored).exists(), "deleting removes the file from storage"

    resp = client.post(_folder_team_url(tournament, team), {"file": _upload(name="report.pdf")})
    assert resp.status_code in (302, 303)
    team_file = CabinetFile.objects.get(
        tournament=tournament, team=team, original_name="report.pdf"
    )
    assert team_file.league_id is None
    list_resp = client.get(_folder_team_url(tournament, team))
    assert list_resp.status_code == 200
    assert b"report.pdf" in list_resp.content
    dl_resp = client.get(_serve_url(tournament, team_file))
    assert dl_resp.status_code == 200
    assert b"".join(dl_resp.streaming_content) == b"hello world"
    del_resp = client.post(_folder_team_url(tournament, team), {"delete": team_file.pk})
    assert del_resp.status_code in (302, 303)
    assert not CabinetFile.objects.filter(pk=team_file.pk).exists()

    count = CabinetFile.objects.count()
    with monkeypatch.context() as patch:
        patch.setattr(CabinetFileUploadForm, "MAX_FILE_BYTES", 5)
        resp = client.post(_folder_league_url(tournament, league), {"file": _upload()}, follow=True)
    assert CabinetFile.objects.count() == count
    assert b"too large" in resp.content

    linked = CabinetFileFactory(tournament=tournament, league=league)
    item = DocumentFactory(league=league)
    item.linked_files.add(linked)
    page = client.post(_folder_league_url(tournament, league), {"delete": linked.pk})
    assert page.status_code == 200 and item.name.encode() in page.content
    assert CabinetFile.objects.filter(pk=linked.pk).exists()
    done = client.post(
        _folder_league_url(tournament, league), {"delete": linked.pk, "confirm": "1"}
    )
    assert done.status_code == 302
    assert not CabinetFile.objects.filter(pk=linked.pk).exists()

    elsewhere = CabinetFileFactory(tournament=tournament, team=team)
    response = client.post(_folder_league_url(tournament, league), {"delete": elsewhere.pk})
    assert response.status_code == 404
    assert CabinetFile.objects.filter(pk=elsewhere.pk).exists()

    tournament.is_archived = True
    tournament.save(update_fields=["is_archived"])
    count = CabinetFile.objects.count()
    response = client.post(_folder_league_url(tournament, league), {"file": _upload()})
    assert response.status_code == 423
    assert CabinetFile.objects.count() == count, "an archived tournament refuses cabinet writes"
