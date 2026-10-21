"""Team CSV import: upload + preview, and the transactional confirm."""

import pytest
from auditlog.models import LogEntry
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from core.models import Team
from core.tests.factories import LeagueFactory, TeamFactory
from tests.helpers import assert_access

pytestmark = pytest.mark.django_db

HEADER = "name,country,seed,start_number,mentor_name,mentor_email,members"


def _url(name, league):
    return reverse(
        f"tournament:{name}", kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev}
    )


def _csv(*rows: str, body: bytes | None = None) -> SimpleUploadedFile:
    if body is None:
        body = (HEADER + "\n" + "\n".join(rows) + "\n").encode()
    return SimpleUploadedFile("teams.csv", body, content_type="text/csv")


def _stash_key(league):
    return f"team_import:{league.pk}"


def _upload(client, league, *rows, **kwargs):
    return client.post(_url("team_import", league), {"csv_file": _csv(*rows, **kwargs)})


def _import(client, league, *rows):
    """Upload rows, then confirm; returns the followed confirm response."""
    _upload(client, league, *rows)
    return client.post(_url("team_import_confirm", league), follow=True)


def _flash(response):
    return [m.message for m in response.context["messages"]]


def test_upload_access(client_for, league):
    assert_access(client_for, _url("team_import", league), anon=404, editor=403)
    assert b"CSV file" in client_for("host").get(_url("team_import", league)).content


def test_confirm_is_host_only(client_for, public_tournament, league):
    assert_access(client_for, _url("team_import_confirm", league), method="post", editor=403)


@pytest.mark.parametrize(
    "kwargs, expected",
    [
        ({"body": b"name,country\nalice,SK\n"}, b"Missing columns"),
        ({"body": b"x" * (1024 * 1024 + 1)}, b"File too large"),
    ],
)
def test_upload_file_errors_rerender_form_without_stash(host_client, league, kwargs, expected):
    response = _upload(host_client, league, **kwargs)
    assert response.status_code == 200
    assert expected in response.content
    assert _stash_key(league) not in host_client.session


def test_upload_row_errors_preview_without_confirm_or_stash(host_client, league):
    response = _upload(host_client, league, "Alice,SK,,,,,", "Bob,XX,,,,,")
    assert b"Alice" in response.content
    assert b"Bob" in response.content
    assert b"Confirm import" not in response.content
    assert _stash_key(league) not in host_client.session


def test_upload_valid_rows_stash_per_league(host_client, league):
    TeamFactory(league=league, name="Existing")
    response = _upload(host_client, league, "Existing,SK,,,,,", "Brand New,US,,,,,")
    assert b"Confirm import" in response.content
    assert b"1 new" in response.content
    assert b"1 update" in response.content
    other = LeagueFactory(tournament=league.tournament, abbrev="BB")
    _upload(host_client, other, "Bob,US,,,,,")

    stash = host_client.session[_stash_key(league)]
    assert stash["summary"] == {"create": 1, "update": 1, "error": 0}
    assert len(stash["rows"]) == 2
    assert host_client.session[_stash_key(other)]["rows"][0]["data"]["name"] == "Bob"


def test_confirm_without_stash_redirects_to_upload(host_client, league):
    response = host_client.post(_url("team_import_confirm", league))
    assert response.status_code == 302
    assert response.url == _url("team_import", league)


def test_confirm_creates_rows_with_audit_log(host_client, league):
    response = _import(
        host_client, league, "Alice,SK,,,,,", "Bob,US,1,7,Mentor,bob@example.test,Jr"
    )
    assert response.redirect_chain == [(_url("team_list", league), 302)]
    bob = Team.objects.get(league=league, name="Bob")
    assert (bob.seed, bob.start_number, bob.mentor_email) == (1, 7, "bob@example.test")
    alice = Team.objects.get(league=league, name="Alice")
    actions = {e.action for e in LogEntry.objects.get_for_object(alice)}
    assert LogEntry.Action.CREATE in actions
    assert _stash_key(league) not in host_client.session


def test_confirm_sparse_update_keeps_blank_cells(host_client, league):
    existing = TeamFactory(
        league=league, name="Alice", country="JP", mentor_name="Keep Me", start_number=42
    )
    _import(host_client, league, "Alice,SK,,,New Mentor,,")
    existing.refresh_from_db()
    assert (existing.country.code, existing.mentor_name, existing.start_number) == (
        "SK",
        "New Mentor",
        42,
    )
    changes = set()
    for entry in LogEntry.objects.get_for_object(existing):
        if entry.action == LogEntry.Action.UPDATE:
            changes.update(entry.changes_dict)
    assert {"country", "mentor_name"} <= changes


def test_confirm_rolls_back_on_integrity_error(host_client, league):
    _upload(host_client, league, "Alice,SK,,,,,", "Bob,US,,7,,,")
    TeamFactory(league=league, name="Intruder", start_number=7)  # races Bob's start number
    response = host_client.post(_url("team_import_confirm", league), follow=True)
    assert response.redirect_chain == [(_url("team_import", league), 302)]
    assert not Team.objects.filter(name__in=["Alice", "Bob"]).exists()
    assert _stash_key(league) not in host_client.session
    messages = _flash(response)
    assert any("row 3" in m and "Bob" in m for m in messages), messages
    assert any("another constraint collision" in m for m in messages), messages
    assert not any("UNIQUE constraint failed" in m for m in messages), messages


def test_confirm_rolls_back_when_update_target_was_deleted(host_client, league):
    existing = TeamFactory(league=league, name="Alice")
    _upload(host_client, league, "Alice,SK,,,,,")
    existing.delete()
    response = host_client.post(_url("team_import_confirm", league), follow=True)
    assert response.redirect_chain == [(_url("team_import", league), 302)]
    assert any("deleted after preview" in m for m in _flash(response))
    assert not Team.objects.filter(league=league).exists()
    assert _stash_key(league) not in host_client.session
