"""Tests for the CSV import upload + preview flow (#12).

Commit flow tests live in Task 12's companion test additions.
"""

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from core.models import TournamentMembership
from core.tests.factories import (
    LeagueFactory,
    TeamFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)

pytestmark = pytest.mark.django_db


HEADER = "name,country,seed,start_number,mentor_name,mentor_email,members"


def _upload_url(tournament, league):
    return reverse(
        "tournament:team_import",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev},
    )


def _login_host(client, tournament):
    host = UserFactory()
    TournamentMembershipFactory(
        user=host, tournament=tournament, role=TournamentMembership.Role.HOST
    )
    client.force_login(host)


def _make_csv(rows: list[str]) -> SimpleUploadedFile:
    body = (HEADER + "\n" + "\n".join(rows) + "\n").encode("utf-8")
    return SimpleUploadedFile("teams.csv", body, content_type="text/csv")


# ---------------------------------------------------------------------------
# Auth gates
# ---------------------------------------------------------------------------


def test_upload_view_anon_on_private_404s(client):
    t = TournamentFactory(is_public=False)
    league = LeagueFactory(tournament=t, abbrev="IR")
    response = client.get(_upload_url(t, league))
    assert response.status_code == 404


def test_upload_view_editor_gets_403(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    editor = UserFactory()
    TournamentMembershipFactory(user=editor, tournament=t, role=TournamentMembership.Role.EDITOR)
    client.force_login(editor)
    response = client.get(_upload_url(t, league))
    assert response.status_code == 403


def test_upload_view_host_get_shows_upload_form(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    _login_host(client, t)
    response = client.get(_upload_url(t, league))
    assert response.status_code == 200
    assert b"CSV file" in response.content


# ---------------------------------------------------------------------------
# Upload POST behaviour
# ---------------------------------------------------------------------------


def test_upload_with_bad_header_rerenders_upload_form(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    _login_host(client, t)
    bad = SimpleUploadedFile(
        "teams.csv",
        b"name,country\nalice,SK\n",
        content_type="text/csv",
    )
    response = client.post(_upload_url(t, league), data={"csv_file": bad})
    assert response.status_code == 200
    assert b"Missing columns" in response.content
    # No session stash on file errors
    assert f"team_import:{league.pk}" not in client.session


def test_upload_with_row_errors_renders_preview_without_stash(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    _login_host(client, t)
    csv = _make_csv(
        [
            "Alice,SK,,,,,",  # ok
            "Bob,XX,,,,,",  # invalid country
        ]
    )
    response = client.post(_upload_url(t, league), data={"csv_file": csv})
    assert response.status_code == 200
    # Preview page shown (table)
    assert b"Alice" in response.content
    assert b"Bob" in response.content
    # Confirm button NOT rendered because there are errors
    assert b"Confirm import" not in response.content
    # No session stash
    assert f"team_import:{league.pk}" not in client.session


def test_upload_with_all_valid_rows_stashes_payload(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    _login_host(client, t)
    csv = _make_csv(
        [
            "Alice,SK,,,,,",
            "Bob,US,,,,,",
        ]
    )
    response = client.post(_upload_url(t, league), data={"csv_file": csv})
    assert response.status_code == 200
    assert b"Confirm import" in response.content
    key = f"team_import:{league.pk}"
    assert key in client.session
    stash = client.session[key]
    assert stash["summary"] == {"create": 2, "update": 0, "error": 0}
    assert len(stash["rows"]) == 2


def test_upload_shows_summary_tally_in_preview(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    TeamFactory(league=league, name="Existing")
    _login_host(client, t)
    csv = _make_csv(
        [
            "Existing,SK,,,,,",  # update
            "Brand New,US,,,,,",  # create
        ]
    )
    response = client.post(_upload_url(t, league), data={"csv_file": csv})
    assert response.status_code == 200
    body = response.content
    assert b"1 new" in body
    assert b"1 update" in body


def test_upload_stash_is_keyed_by_league(client):
    """Host working on two leagues does not clobber stashes."""
    t = TournamentFactory(is_public=True)
    league_a = LeagueFactory(tournament=t, abbrev="AA")
    league_b = LeagueFactory(tournament=t, abbrev="BB")
    _login_host(client, t)

    csv_a = _make_csv(["Alice,SK,,,,,"])
    client.post(_upload_url(t, league_a), data={"csv_file": csv_a})

    csv_b = _make_csv(["Bob,US,,,,,"])
    client.post(_upload_url(t, league_b), data={"csv_file": csv_b})

    key_a = f"team_import:{league_a.pk}"
    key_b = f"team_import:{league_b.pk}"
    assert key_a in client.session
    assert key_b in client.session
    assert client.session[key_a]["rows"][0]["data"]["name"] == "Alice"
    assert client.session[key_b]["rows"][0]["data"]["name"] == "Bob"


def test_upload_over_1mb_rejected_at_form_level(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    _login_host(client, t)
    big = SimpleUploadedFile(
        "big.csv",
        b"x" * (1024 * 1024 + 1),
        content_type="text/csv",
    )
    response = client.post(_upload_url(t, league), data={"csv_file": big})
    assert response.status_code == 200
    assert b"File too large" in response.content
    assert f"team_import:{league.pk}" not in client.session
