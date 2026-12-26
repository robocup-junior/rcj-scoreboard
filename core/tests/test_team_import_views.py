"""Team CSV import: upload + preview, and the transactional confirm."""

import pytest

from core.models import TeamContact
from core.teams.csv_import import COLUMNS
from core.tests.factories import LeagueFactory, TeamFactory
from core.tests.team_import_views_helpers import (
    _confirm,
    _contacts_body,
    _messaging_row,
    _reupload,
    _seed_consented_pat,
    _stash_key,
    _upload,
    _url,
)

pytestmark = pytest.mark.django_db


NARROW = tuple(
    c
    for c in COLUMNS
    if c not in {"contact_discord", "contact_phone", "contact_consent", "contact_keep"}
)


def test_upload_page_file_errors_and_previews_stash_nothing_until_valid(host_client, league):
    page = host_client.get(_url("team_import", league)).content.decode()
    assert _url("team_import_template", league) in page
    assert "What goes in each column" in page
    for column in ("contact_discord", "contact_phone", "contact_consent", "contact_keep"):
        assert column in page

    for kwargs, expected in (
        ({"body": b"country\nSK\n"}, b"Missing columns"),
        ({"body": b"x" * (1024 * 1024 + 1)}, b"File too large"),
    ):
        response = _upload(host_client, league, **kwargs)
        assert response.status_code == 400 and expected in response.content, expected
        assert _stash_key(league) not in host_client.session, expected
    response = _upload(host_client, league, "Alice,SK,,,,,", "Bob,,x,,,,")
    assert b"Alice" in response.content and b"Bob" in response.content
    assert b"Confirm import" not in response.content
    assert _stash_key(league) not in host_client.session
    # A contact line with an unknown kind blocks the whole import.
    body = _contacts_body(
        {"name": "Team", "contact_kind": "mentor", "contact_email": "pat@x.test"},
        {"contact_kind": "coach", "contact_name": "Sam", "contact_email": "sam@x.test"},
    )
    response = _upload(host_client, league, body=body)
    assert b"choose mentor or member." in response.content
    assert b"Confirm import" not in response.content
    assert _stash_key(league) not in host_client.session
    # Messaging cells (Discord, phone, consent) are checked row by row (#384).
    for cells, message in (
        ({"contact_phone": "+491512345678"}, "needs contact_consent = yes"),
        ({"contact_keep": "yes"}, "contact_keep = yes needs contact_consent"),
        ({"contact_consent": "maybe"}, "use yes or no"),
        ({"contact_phone": "12", "contact_consent": "yes"}, "country code"),
        ({"contact_discord": "a b", "contact_consent": "yes"}, "Discord username"),
    ):
        response = _upload(host_client, league, body=_contacts_body(_messaging_row(**cells)))
        assert message in response.content.decode(), message
        assert _stash_key(league) not in host_client.session, message

    # Valid rows stash per league, and the preview says what an existing team loses.
    TeamFactory(league=league, name="Existing", seed=3)
    response = _upload(host_client, league, "Existing,SK,2,,,,", "Brand New,US,,,,,")
    html = response.content.decode()
    assert "Confirm import" in html and "1 new" in html and "1 update" in html
    assert "<strong>Replaces:</strong>" in html
    assert "1 existing team: Existing (seed 3 to 2; region empty to slovakia)" in html
    assert "plus 1 new team added" in html
    assert "blank cells" not in html  # new teams: the 'by' line names the additions
    other = LeagueFactory(tournament=league.tournament, abbrev="BB")
    _upload(host_client, other, "Bob,US,,,,,")
    stash = host_client.session[_stash_key(league)]
    assert stash["summary"] == {"create": 1, "update": 1, "error": 0}
    assert len(stash["rows"]) == 2
    assert host_client.session[_stash_key(other)]["rows"][0]["data"]["name"] == "Bob"


def test_consent_loss_is_previewed_and_each_choice_is_applied(host_client, league):
    first = _seed_consented_pat(host_client, league)
    body = _reupload(host_client, league, contact_name="pat old ").content.decode()
    assert "1 contact loses consent" in body
    assert 'name="decision-' in body
    assert "Skip" in body and "Change" in body and "Replace" in body
    response = _reupload(host_client, league, contact_name="Pat Old")
    assert "lose consent" not in response.content.decode()  # an exact match loses nothing

    _reupload(host_client, league, contact_name="pat old ")
    _confirm(host_client, league, "change")
    changed = TeamContact.objects.get()
    assert changed.name == "pat old"
    assert changed.consent_at == first.consent_at and changed.discord_handle == "pat.m"

    _reupload(host_client, league, contact_name="Pat New")
    _confirm(host_client, league, "skip")
    contact = TeamContact.objects.get()
    assert (contact.pk, contact.name) == (changed.pk, "pat old")
    assert contact.consent_at == first.consent_at

    _reupload(host_client, league, contact_name="pat old", contact_email="pat.new@example.org")
    _confirm(host_client, league, "add")
    old, new = TeamContact.objects.order_by("pk")
    assert old.pk == changed.pk and old.consent_at == first.consent_at
    assert new.email == "pat.new@example.org" and new.consent_at is None

    _reupload(host_client, league, contact_name="Pat New")
    _confirm(host_client, league, "bogus")  # an unknown choice falls back to replace
    assert TeamContact.objects.get().consent_at is None
