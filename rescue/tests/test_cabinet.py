"""Regression tests for the Cabinet team-file-repository slice
(rescue/cabinet.py)."""

import pathlib

import pytest
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from core.models import TournamentMembership
from core.tests.factories import TeamFactory, TournamentFactory
from rescue.forms import CabinetFileUploadForm
from rescue.models import CabinetFile
from rescue.portal import get_or_create_team_profile
from rescue.tests.factories import CabinetFileFactory
from rescue.tests.test_views import _member, _rescue_league

pytestmark = pytest.mark.django_db


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _upload(name="handout.txt", content=b"hello world", content_type="text/plain"):
    return SimpleUploadedFile(name, content, content_type=content_type)


def _team_token(team):
    return get_or_create_team_profile(team).access_token


def _browse_url(tournament):
    return reverse("rescue:cabinet_browse", kwargs={"slug": tournament.slug})


def _folder_league_url(tournament, league):
    return reverse(
        "rescue:cabinet_league", kwargs={"slug": tournament.slug, "abbrev": league.abbrev}
    )


def _folder_team_url(tournament, team):
    return reverse("rescue:cabinet_team", kwargs={"slug": tournament.slug, "team_pk": team.pk})


def _serve_url(tournament, cabinet_file):
    return reverse(
        "rescue:cabinet_file", kwargs={"slug": tournament.slug, "file_pk": cabinet_file.pk}
    )


def _portal_url(tournament, team, token):
    return reverse(
        "rescue:team_cabinet",
        kwargs={"slug": tournament.slug, "team_pk": team.pk, "token": token},
    )


def _portal_download_url(tournament, team, token, cabinet_file):
    return reverse(
        "rescue:team_cabinet_file",
        kwargs={
            "slug": tournament.slug,
            "team_pk": team.pk,
            "token": token,
            "file_pk": cabinet_file.pk,
        },
    )


def _portal_home_url(tournament, team, token):
    return reverse(
        "rescue:team_portal_home",
        kwargs={"slug": tournament.slug, "team_pk": team.pk, "token": token},
    )


# ---------------------------------------------------------------------------
# Model invariant
# ---------------------------------------------------------------------------


def test_full_clean_rejects_both_league_and_team_set():
    tournament = TournamentFactory()
    league = _rescue_league(tournament)
    team = TeamFactory(league=league)
    cabinet_file = CabinetFile(
        tournament=tournament, league=league, team=team, file=_upload(), original_name="x.txt"
    )
    with pytest.raises(ValidationError):
        cabinet_file.full_clean()


def test_full_clean_rejects_neither_league_nor_team_set():
    tournament = TournamentFactory()
    cabinet_file = CabinetFile(tournament=tournament, file=_upload(), original_name="x.txt")
    with pytest.raises(ValidationError):
        cabinet_file.full_clean()


def test_clean_rejects_league_from_a_different_tournament():
    other_tournament = TournamentFactory()
    league = _rescue_league(TournamentFactory())
    cabinet_file = CabinetFile(
        tournament=other_tournament, league=league, file=_upload(), original_name="x.txt"
    )
    with pytest.raises(ValidationError):
        cabinet_file.full_clean()


def test_full_clean_accepts_league_only_or_team_only():
    tournament = TournamentFactory()
    league = _rescue_league(tournament)
    team = TeamFactory(league=league)
    CabinetFile(
        tournament=tournament, league=league, file=_upload(), original_name="x.txt"
    ).full_clean()
    CabinetFile(
        tournament=tournament, team=team, file=_upload(), original_name="y.txt"
    ).full_clean()


# ---------------------------------------------------------------------------
# Host: browse
# ---------------------------------------------------------------------------


def test_cabinet_browse_lists_leagues_and_teams_with_counts(client):
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    team = TeamFactory(league=league)
    CabinetFileFactory(tournament=tournament, league=league)
    CabinetFileFactory(tournament=tournament, team=team)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.get(_browse_url(tournament))
    html = resp.content.decode()

    assert resp.status_code == 200
    assert league.abbrev in html
    assert team.name in html
    assert _folder_league_url(tournament, league) in html
    assert _folder_team_url(tournament, team) in html


def test_editor_forbidden_from_cabinet_browse(client):
    tournament = TournamentFactory(is_public=False)
    client.force_login(_member(tournament, TournamentMembership.Role.EDITOR))
    resp = client.get(_browse_url(tournament))
    assert resp.status_code == 403


# ---------------------------------------------------------------------------
# Host: folder (upload / list / download / delete)
# ---------------------------------------------------------------------------


def test_host_can_upload_list_download_league_file(client, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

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
    league = _rescue_league(tournament)
    team = TeamFactory(league=league)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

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
    league = _rescue_league(tournament)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))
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
    league = _rescue_league(tournament)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.post(_folder_league_url(tournament, league), {"file": _upload()}, follow=True)
    assert CabinetFile.objects.count() == 0
    assert b"too large" in resp.content


def test_editor_forbidden_from_cabinet_upload(client):
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    client.force_login(_member(tournament, TournamentMembership.Role.EDITOR))

    resp = client.post(_folder_league_url(tournament, league), {"file": _upload()})
    assert resp.status_code == 403
    assert not CabinetFile.objects.filter(league=league).exists()


def test_editor_forbidden_from_cabinet_delete(client):
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    cabinet_file = CabinetFileFactory(tournament=tournament, league=league)
    client.force_login(_member(tournament, TournamentMembership.Role.EDITOR))

    resp = client.post(_folder_league_url(tournament, league), {"delete": cabinet_file.pk})
    assert resp.status_code == 403
    assert CabinetFile.objects.filter(pk=cabinet_file.pk).exists()


# ---------------------------------------------------------------------------
# Team portal (read-only, token-gated)
# ---------------------------------------------------------------------------


def test_team_portal_lists_own_league_and_team_files_only(client):
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    team = TeamFactory(league=league)
    other_team = TeamFactory(league=league)
    league_file = CabinetFileFactory(tournament=tournament, league=league)
    team_file = CabinetFileFactory(tournament=tournament, team=team)
    other_team_file = CabinetFileFactory(tournament=tournament, team=other_team)
    token = _team_token(team)

    resp = client.get(_portal_url(tournament, team, token))

    assert resp.status_code == 200
    assert league_file.original_name.encode() in resp.content
    assert team_file.original_name.encode() in resp.content
    assert other_team_file.original_name.encode() not in resp.content


def test_team_portal_can_download_own_league_and_team_files(client, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    team = TeamFactory(league=league)
    league_file = CabinetFileFactory(tournament=tournament, league=league)
    team_file = CabinetFileFactory(tournament=tournament, team=team)
    token = _team_token(team)

    league_resp = client.get(_portal_download_url(tournament, team, token, league_file))
    team_resp = client.get(_portal_download_url(tournament, team, token, team_file))

    assert league_resp.status_code == 200
    assert b"".join(league_resp.streaming_content) == b"hello world"
    assert team_resp.status_code == 200
    assert b"".join(team_resp.streaming_content) == b"hello world"


def test_team_portal_cannot_download_another_teams_team_file(client, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    team = TeamFactory(league=league)
    other_team = TeamFactory(league=league)
    other_team_file = CabinetFileFactory(tournament=tournament, team=other_team)
    token = _team_token(team)

    resp = client.get(_portal_download_url(tournament, team, token, other_team_file))

    assert resp.status_code == 404


def test_team_portal_can_download_another_leagues_broadcast_file(client, settings, tmp_path):
    """Recorded source quirk-to-keep (migration plan Phase 4/5, Quirks
    catalogue): any team token can read any league's broadcast folder in
    the same tournament, not just its own league's -- only team folders
    are strictly per-caller."""
    settings.MEDIA_ROOT = tmp_path
    tournament = TournamentFactory(is_public=False)
    league_a = _rescue_league(tournament, abbrev="RSA")
    league_b = _rescue_league(tournament, abbrev="RSB")
    team = TeamFactory(league=league_a)
    other_league_file = CabinetFileFactory(tournament=tournament, league=league_b)
    token = _team_token(team)

    resp = client.get(_portal_download_url(tournament, team, token, other_league_file))

    assert resp.status_code == 200
    assert b"".join(resp.streaming_content) == b"hello world"


def test_wrong_token_gets_404_on_portal_cabinet(client):
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    team = TeamFactory(league=league)
    _team_token(team)  # ensure the profile (and a real token) exist

    resp = client.get(_portal_url(tournament, team, "not-the-real-token"))

    assert resp.status_code == 404


def test_valid_token_needs_no_login_for_portal_cabinet(client):
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    team = TeamFactory(league=league)
    token = _team_token(team)

    resp = client.get(_portal_url(tournament, team, token))

    assert resp.status_code == 200


# ---------------------------------------------------------------------------
# Portal home card (conditional render)
# ---------------------------------------------------------------------------


def test_portal_home_hides_cabinet_card_without_files(client):
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    team = TeamFactory(league=league)
    token = _team_token(team)

    resp = client.get(_portal_home_url(tournament, team, token))

    assert resp.status_code == 200
    assert b"Cabinet" not in resp.content


def test_portal_home_shows_cabinet_card_with_league_file(client):
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    team = TeamFactory(league=league)
    CabinetFileFactory(tournament=tournament, league=league)
    token = _team_token(team)

    resp = client.get(_portal_home_url(tournament, team, token))

    assert resp.status_code == 200
    assert b"Cabinet" in resp.content
    assert _portal_url(tournament, team, token).encode() in resp.content


def test_portal_home_shows_cabinet_card_with_team_file(client):
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    team = TeamFactory(league=league)
    CabinetFileFactory(tournament=tournament, team=team)
    token = _team_token(team)

    resp = client.get(_portal_home_url(tournament, team, token))

    assert resp.status_code == 200
    assert b"Cabinet" in resp.content


# ---------------------------------------------------------------------------
# Landing page link
# ---------------------------------------------------------------------------


def test_landing_page_links_to_cabinet_browse_for_hosts_only(client):
    tournament = TournamentFactory(is_public=False)
    landing = reverse("rescue:landing", kwargs={"slug": tournament.slug})

    client.force_login(_member(tournament, TournamentMembership.Role.HOST))
    assert _browse_url(tournament).encode() in client.get(landing).content

    # The cabinet is host-only, so an editor must not get a link that 403s (#241).
    client.force_login(_member(tournament, TournamentMembership.Role.EDITOR))
    assert _browse_url(tournament).encode() not in client.get(landing).content
