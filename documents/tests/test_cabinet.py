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
    add_staff,
    make_rescue_league,
)
from documents.forms import CabinetFileUploadForm
from documents.models import CabinetFile
from documents.tests.factories import CabinetFileFactory, DocumentFactory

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
# Model invariant
# ---------------------------------------------------------------------------


def test_full_clean_rejects_both_league_and_team_set():
    tournament = TournamentFactory()
    league = make_rescue_league(tournament)
    team = TeamFactory(league=league)
    cabinet_file = CabinetFile(
        tournament=tournament, league=league, team=team, file=_upload(), original_name="x.txt"
    )
    with pytest.raises(ValidationError):
        cabinet_file.full_clean()


def test_clean_rejects_league_from_a_different_tournament():
    other_tournament = TournamentFactory()
    league = make_rescue_league(TournamentFactory())
    cabinet_file = CabinetFile(
        tournament=other_tournament, league=league, file=_upload(), original_name="x.txt"
    )
    with pytest.raises(ValidationError):
        cabinet_file.full_clean()


# ---------------------------------------------------------------------------
# Host: browse
# ---------------------------------------------------------------------------


def test_cabinet_browse_lists_leagues_and_teams_with_counts(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    team = TeamFactory(league=league)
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


def test_judge_forbidden_from_cabinet_browse(client):
    tournament = TournamentFactory(is_public=False)
    client.force_login(add_staff(tournament, "rescue.judge"))
    resp = client.get(_browse_url(tournament))
    assert resp.status_code == 403


# ---------------------------------------------------------------------------
# Host: folder (upload / list / download / delete)
# ---------------------------------------------------------------------------


def test_host_can_upload_list_download_league_file(client, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))

    resp = client.post(_folder_league_url(tournament, league), {"file": _upload()})
    assert resp.status_code in (302, 303)

    cabinet_file = CabinetFile.objects.get(tournament=tournament, league=league)
    assert cabinet_file.original_name == "handout.txt"
    assert cabinet_file.content_type == "text/plain"
    assert cabinet_file.size == len(b"hello world")
    assert cabinet_file.team_id is None

    list_resp = client.get(_folder_league_url(tournament, league))
    assert list_resp.status_code == 200
    assert b"handout.txt" in list_resp.content

    dl_resp = client.get(_serve_url(tournament, cabinet_file))
    assert dl_resp.status_code == 200
    assert b"".join(dl_resp.streaming_content) == b"hello world"


def test_host_can_upload_list_download_delete_team_file(client, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    team = TeamFactory(league=league)
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))

    resp = client.post(_folder_team_url(tournament, team), {"file": _upload(name="report.pdf")})
    assert resp.status_code in (302, 303)

    cabinet_file = CabinetFile.objects.get(tournament=tournament, team=team)
    assert cabinet_file.original_name == "report.pdf"
    assert cabinet_file.league_id is None

    list_resp = client.get(_folder_team_url(tournament, team))
    assert list_resp.status_code == 200
    assert b"report.pdf" in list_resp.content

    dl_resp = client.get(_serve_url(tournament, cabinet_file))
    assert dl_resp.status_code == 200
    assert b"".join(dl_resp.streaming_content) == b"hello world"

    del_resp = client.post(_folder_team_url(tournament, team), {"delete": cabinet_file.pk})
    assert del_resp.status_code in (302, 303)
    assert not CabinetFile.objects.filter(pk=cabinet_file.pk).exists()


def test_deleting_cabinet_file_removes_file_from_storage(
    client, settings, tmp_path, django_capture_on_commit_callbacks
):
    settings.MEDIA_ROOT = tmp_path
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))
    client.post(_folder_league_url(tournament, league), {"file": _upload()})
    cabinet_file = CabinetFile.objects.get(tournament=tournament, league=league)
    stored = cabinet_file.file.path
    assert (tmp_path / cabinet_file.file.name).exists()

    # Storage cleanup is deferred to transaction.on_commit; execute the
    # captured callbacks the way a real request commit would.
    with django_capture_on_commit_callbacks(execute=True):
        client.post(_folder_league_url(tournament, league), {"delete": cabinet_file.pk})

    assert not CabinetFile.objects.filter(pk=cabinet_file.pk).exists()
    assert not pathlib.Path(stored).exists()


def test_oversize_upload_is_rejected(client, settings, tmp_path, monkeypatch):
    settings.MEDIA_ROOT = tmp_path
    monkeypatch.setattr(CabinetFileUploadForm, "MAX_FILE_BYTES", 5)
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))

    resp = client.post(_folder_league_url(tournament, league), {"file": _upload()}, follow=True)
    assert CabinetFile.objects.count() == 0
    assert b"too large" in resp.content


def test_judge_forbidden_from_cabinet_upload(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    client.force_login(add_staff(tournament, "rescue.judge"))

    resp = client.post(_folder_league_url(tournament, league), {"file": _upload()})
    assert resp.status_code == 403
    assert not CabinetFile.objects.filter(league=league).exists()


def test_judge_forbidden_from_cabinet_delete(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    cabinet_file = CabinetFileFactory(tournament=tournament, league=league)
    client.force_login(add_staff(tournament, "rescue.judge"))

    resp = client.post(_folder_league_url(tournament, league), {"delete": cabinet_file.pk})
    assert resp.status_code == 403
    assert CabinetFile.objects.filter(pk=cabinet_file.pk).exists()


def test_team_folders_offer_view_as_team_and_no_private_link(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    team = TeamFactory(league=league)
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))
    portal = f"/t/{tournament.slug}/team/{team.pk}/"

    for url in (
        _folder_team_url(tournament, team),
        _folder_league_url(tournament, league),
        reverse("cabinet:everyone", kwargs={"slug": tournament.slug}),
        _browse_url(tournament),
    ):
        html = client.get(url).content.decode()
        assert team.name in html
        for text in ("Portal link", "portal link", "Copy link", "Regenerate link"):
            assert text not in html, (url, text)
        # The one way in for staff is View as team, which brings them back to this page; the
        # picker's cards are links themselves and carry none.
        assert (f'href="{portal}?next=' in html) is (url != _browse_url(tournament)), url


def test_a_file_linked_from_an_item_is_deleted_only_after_confirmation(client, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    cabinet_file = CabinetFileFactory(tournament=tournament, league=league)
    item = DocumentFactory(league=league)
    item.linked_files.add(cabinet_file)
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))

    page = client.post(_folder_league_url(tournament, league), {"delete": cabinet_file.pk})
    assert page.status_code == 200 and item.name.encode() in page.content
    assert CabinetFile.objects.filter(pk=cabinet_file.pk).exists()

    done = client.post(
        _folder_league_url(tournament, league), {"delete": cabinet_file.pk, "confirm": "1"}
    )
    assert done.status_code == 302
    assert not CabinetFile.objects.filter(pk=cabinet_file.pk).exists()


def test_another_folders_file_cannot_be_deleted_through_this_folder(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    team = TeamFactory(league=league)
    cabinet_file = CabinetFileFactory(tournament=tournament, team=team)
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))

    response = client.post(_folder_league_url(tournament, league), {"delete": cabinet_file.pk})

    assert response.status_code == 404
    assert CabinetFile.objects.filter(pk=cabinet_file.pk).exists()


def test_an_archived_tournament_refuses_cabinet_writes(client, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    tournament.is_archived = True
    tournament.save(update_fields=["is_archived"])
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))

    response = client.post(_folder_league_url(tournament, league), {"file": _upload()})

    assert response.status_code == 423
    assert not CabinetFile.objects.exists()
