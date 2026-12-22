"""A CSV choice belongs to the person the host saw during preview."""

import pytest
from django.urls import reverse

from core.models import TeamContact
from core.tests.team_import_views_helpers import (
    _confirm,
    _reupload,
    _seed_consented_pat,
    _stash_key,
)
from tests.helpers import team_edit_token

pytestmark = pytest.mark.django_db


def edit_person(client, league, contact, name):
    response = client.post(
        reverse(
            "tournament:team_edit",
            kwargs={
                "slug": league.tournament.slug,
                "abbrev": league.abbrev,
                "pk": contact.team_id,
            },
        ),
        {
            "name": contact.team.name,
            "token": team_edit_token(contact.team),
            "contacts-TOTAL_FORMS": "1",
            "contacts-INITIAL_FORMS": "1",
            "contacts-0-id": contact.pk,
            "contacts-0-kind": "mentor",
            "contacts-0-name": name,
            "contacts-0-email": contact.email,
            "contacts-0-discord_handle": "replacement.person",
            "contacts-0-phone": "+491512345678",
            "contacts-0-consent": "on",
            "contacts-0-keep_after_archive": "on",
        },
    )
    assert response.status_code == 302
    contact.refresh_from_db()
    return contact


@pytest.mark.parametrize("choice", ["change", "skip", "replace"])
def test_changed_person_after_csv_preview_refuses_all_stale_choices(host_client, league, choice):
    old = _seed_consented_pat(host_client, league)
    _reupload(host_client, league, contact_name="Pat Renamed", seed="7")
    stash = host_client.session[_stash_key(league)]
    [decision] = stash["rows"][0]["decisions"]
    assert decision["stored_name"] == "Pat Old" and decision["stored_email"] == old.email
    replacement = edit_person(host_client, league, old, "Different Person")
    saved = (
        replacement.pk,
        replacement.name,
        replacement.phone,
        replacement.discord_handle,
        replacement.consent_at,
        replacement.consent_by_id,
        replacement.consent_source,
        replacement.keep_after_archive,
    )
    original_seed = replacement.team.seed
    response = _confirm(host_client, league, choice)
    assert response.status_code == 302
    page = host_client.get(response.url)
    current = TeamContact.objects.get(team=replacement.team)
    assert (
        current.pk,
        current.name,
        current.phone,
        current.discord_handle,
        current.consent_at,
        current.consent_by_id,
        current.consent_source,
        current.keep_after_archive,
    ) == saved
    current.team.refresh_from_db()
    assert current.team.seed == original_seed  # whole import, including the team update, rolls back
    assert _stash_key(league) not in host_client.session
    assert b"changed after preview" in page.content


@pytest.mark.parametrize("edit_details", [False, True])
def test_same_previewed_person_can_change_name_and_keep_current_consent(
    host_client, league, edit_details
):
    old = _seed_consented_pat(host_client, league)
    _reupload(host_client, league, contact_name="Pat Renamed")
    if edit_details:
        old = edit_person(host_client, league, old, "Pat Old")
    _confirm(host_client, league, "change")
    current = TeamContact.objects.get()
    assert current.name == "Pat Renamed" and current.consent_at == old.consent_at
    assert current.discord_handle == ("replacement.person" if edit_details else "pat.m")
