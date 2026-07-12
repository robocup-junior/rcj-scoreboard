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


def _list_url(tournament, league):
    return reverse(
        "tournament:team_list",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev},
    )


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


def test_upload_view_host_get_shows_upload_form(host_client_for):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    client = host_client_for(t).client
    response = client.get(_upload_url(t, league))
    assert response.status_code == 200
    assert b"CSV file" in response.content


# ---------------------------------------------------------------------------
# Upload POST behaviour
# ---------------------------------------------------------------------------


def test_upload_with_bad_header_rerenders_upload_form(host_client_for):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    client = host_client_for(t).client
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


def test_upload_with_row_errors_renders_preview_without_stash(host_client_for):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    client = host_client_for(t).client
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


def test_upload_with_all_valid_rows_stashes_payload(host_client_for):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    client = host_client_for(t).client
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


def test_upload_shows_summary_tally_in_preview(host_client_for):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    TeamFactory(league=league, name="Existing")
    client = host_client_for(t).client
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


def test_upload_stash_is_keyed_by_league(host_client_for):
    """Host working on two leagues does not clobber stashes."""
    t = TournamentFactory(is_public=True)
    league_a = LeagueFactory(tournament=t, abbrev="AA")
    league_b = LeagueFactory(tournament=t, abbrev="BB")
    client = host_client_for(t).client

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


def test_upload_over_1mb_rejected_at_form_level(host_client_for):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    client = host_client_for(t).client
    big = SimpleUploadedFile(
        "big.csv",
        b"x" * (1024 * 1024 + 1),
        content_type="text/csv",
    )
    response = client.post(_upload_url(t, league), data={"csv_file": big})
    assert response.status_code == 200
    assert b"File too large" in response.content
    assert f"team_import:{league.pk}" not in client.session


# ---------------------------------------------------------------------------
# TeamImportConfirmView
# ---------------------------------------------------------------------------


def _confirm_url(tournament, league):
    return reverse(
        "tournament:team_import_confirm",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev},
    )


def _stash_upload(client, tournament, league, rows: list[str]):
    """Upload rows and return the session stash for assertions."""
    csv = _make_csv(rows)
    client.post(_upload_url(tournament, league), data={"csv_file": csv})
    return client.session.get(f"team_import:{league.pk}")


def test_confirm_view_editor_gets_403(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    editor = UserFactory()
    TournamentMembershipFactory(user=editor, tournament=t, role=TournamentMembership.Role.EDITOR)
    client.force_login(editor)
    response = client.post(_confirm_url(t, league))
    assert response.status_code == 403


def test_confirm_view_without_stash_redirects_to_upload(host_client_for):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    client = host_client_for(t).client
    response = client.post(_confirm_url(t, league))
    assert response.status_code == 302
    assert response.url == _upload_url(t, league)


def test_confirm_view_happy_path_creates_rows(host_client_for):
    from core.models import Team

    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    client = host_client_for(t).client
    _stash_upload(
        client,
        t,
        league,
        [
            "Alice,SK,,,,,",
            "Bob,US,1,7,Mentor,bob@example.test,Jr",
        ],
    )
    response = client.post(_confirm_url(t, league))
    assert response.status_code == 302
    assert response.url == _list_url(t, league)
    assert Team.objects.filter(league=league, name="Alice").exists()
    assert Team.objects.filter(league=league, name="Bob").exists()
    bob = Team.objects.get(league=league, name="Bob")
    assert bob.seed == 1
    assert bob.start_number == 7
    assert bob.mentor_email == "bob@example.test"
    # Stash cleared on success
    assert f"team_import:{league.pk}" not in client.session


def test_confirm_view_happy_path_updates_existing(host_client_for):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    existing = TeamFactory(
        league=league,
        name="Alice",
        country="JP",
        mentor_name="Old Mentor",
        start_number=None,
    )
    client = host_client_for(t).client
    _stash_upload(client, t, league, ["Alice,SK,,7,New Mentor,,"])
    client.post(_confirm_url(t, league))
    existing.refresh_from_db()
    assert existing.country.code == "SK"
    assert existing.start_number == 7
    assert existing.mentor_name == "New Mentor"


def test_confirm_view_update_with_blank_cells_leaves_existing_values(host_client_for):
    """Sparse update semantics: a blank cell on an update row must
    not overwrite an existing non-blank field value."""
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    existing = TeamFactory(
        league=league,
        name="Alice",
        country="JP",
        mentor_name="Keep Me",
        start_number=42,
    )
    client = host_client_for(t).client
    # country changes; every other field blank → leave alone.
    _stash_upload(client, t, league, ["Alice,SK,,,,,"])
    client.post(_confirm_url(t, league))
    existing.refresh_from_db()
    assert existing.country.code == "SK"
    assert existing.mentor_name == "Keep Me"
    assert existing.start_number == 42


def test_confirm_view_rollback_on_integrity_error(host_client_for):
    """Simulate a concurrent insert causing IntegrityError at commit:
    the whole transaction rolls back, no partial commit, stash is
    cleared, host is redirected to upload with a flash."""
    from core.models import Team

    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    client = host_client_for(t).client
    # Upload: two new creates. Stash has Alice + Bob.
    _stash_upload(
        client,
        t,
        league,
        [
            "Alice,SK,,,,,",
            "Bob,US,,7,,,",
        ],
    )
    # Race: a concurrent insert grabs Bob's start_number=7 before confirm.
    TeamFactory(league=league, name="Intruder", start_number=7)
    response = client.post(_confirm_url(t, league), follow=True)
    assert response.status_code == 200
    assert response.redirect_chain == [(_upload_url(t, league), 302)]
    # No partial commit — Alice should NOT exist despite being first.
    assert not Team.objects.filter(league=league, name="Alice").exists()
    assert not Team.objects.filter(league=league, name="Bob").exists()
    # Stash cleared
    assert f"team_import:{league.pk}" not in client.session
    # Flash message names the failing row (row 3 = header + Alice + Bob)
    # and the team name, so the host can locate the bad row in the CSV.
    messages = [m.message for m in response.context["messages"]]
    assert any("row 3" in m and "Bob" in m for m in messages), messages
    # Stable, user-facing reason — never leak raw DB constraint text.
    assert any(
        "duplicate name or start number, or another constraint collision" in m for m in messages
    ), messages
    assert not any("UNIQUE constraint failed" in m for m in messages), messages


def test_confirm_view_update_row_pk_deleted_since_preview_rolls_back(host_client_for):
    from core.models import Team

    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    existing = TeamFactory(league=league, name="Alice")
    client = host_client_for(t).client
    _stash_upload(client, t, league, ["Alice,SK,,,,,"])
    # Another host deletes Alice between preview and confirm.
    existing.delete()
    response = client.post(_confirm_url(t, league))
    assert response.status_code == 302
    assert response.url == _upload_url(t, league)
    # No team revived; stash cleared.
    assert not Team.objects.filter(league=league, name="Alice").exists()
    assert f"team_import:{league.pk}" not in client.session


def test_confirm_view_produces_auditlog_entries(host_client_for):
    from auditlog.models import LogEntry

    from core.models import Team

    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    client = host_client_for(t).client
    _stash_upload(client, t, league, ["Alice,SK,,,,,"])
    client.post(_confirm_url(t, league))
    alice = Team.objects.get(league=league, name="Alice")
    entries = LogEntry.objects.get_for_object(alice)
    # One CREATE entry
    assert any(e.action == LogEntry.Action.CREATE for e in entries)


def test_confirm_view_update_row_produces_auditlog_update_entry(host_client_for):
    from auditlog.models import LogEntry

    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    existing = TeamFactory(league=league, name="Alice", country="JP", mentor_name="Old")
    client = host_client_for(t).client
    _stash_upload(client, t, league, ["Alice,SK,,,New Mentor,,"])
    client.post(_confirm_url(t, league))

    existing.refresh_from_db()
    entries = LogEntry.objects.get_for_object(existing)
    update_entries = [e for e in entries if e.action == LogEntry.Action.UPDATE]
    assert len(update_entries) >= 1
    # Assert the changed fields are reflected in changes_dict
    change_keys: set[str] = set()
    for e in update_entries:
        change_keys.update(e.changes_dict.keys())
    assert "country" in change_keys
    assert "mentor_name" in change_keys
