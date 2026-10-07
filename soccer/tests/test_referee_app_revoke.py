"""Revoking a match's referee-app links from the match edit page."""

import datetime as dt

import pytest
from auditlog.models import LogEntry
from django.contrib.contenttypes.models import ContentType
from django.urls import reverse
from django.utils import timezone

from soccer.models import Match, MatchCapabilityToken
from soccer.tests.factories import MatchFactory
from soccer.tests.referee_api_helpers import mint_editor_token
from tests.helpers import assert_access

pytestmark = pytest.mark.django_db


@pytest.fixture
def match(stage):
    return MatchFactory(stage=stage)


def _url(name, match):
    kwargs = {"slug": match.stage.league.tournament.slug, "code": match.code}
    return reverse(f"soccer:{name}", kwargs=kwargs)


def _audit(token):
    """The token's UPDATE entries; minting it also logs a CREATE."""
    return LogEntry.objects.filter(
        content_type=ContentType.objects.get_for_model(MatchCapabilityToken),
        object_pk=str(token.pk),
        action=LogEntry.Action.UPDATE,
    )


def test_post_revokes_live_and_consumed_tokens_skips_expired_and_audits(
    editor_client, editor, match
):
    live, raw = mint_editor_token(match)[:2]
    consumed = mint_editor_token(match)[0]
    expired = mint_editor_token(match)[0]
    MatchCapabilityToken.objects.filter(pk=consumed.pk).update(consumed_at=timezone.now())
    MatchCapabilityToken.objects.filter(pk=expired.pk).update(
        expires_at=timezone.now() - dt.timedelta(minutes=1)
    )

    resp = editor_client.post(_url("match_referee_app_revoke", match))

    assert resp.status_code == 302
    assert resp["Location"] == _url("match_edit", match)
    for token in (live, consumed, expired):
        token.refresh_from_db()
    assert live.revoked_at is not None and consumed.revoked_at is not None
    assert expired.revoked_at is None
    entry = _audit(live).get()
    assert (entry.actor_id, entry.action) == (editor.pk, LogEntry.Action.UPDATE)
    assert "revoked_at" in entry.changes_dict
    assert not _audit(expired).exists()
    # The revoked link no longer authenticates.
    detail = editor_client.get(
        reverse("soccer_api:match_detail"), HTTP_AUTHORIZATION=f"Bearer {raw}"
    )
    assert detail.status_code == 401


def test_revoke_is_idempotent(editor_client, match):
    token = mint_editor_token(match)[0]
    url = _url("match_referee_app_revoke", match)
    editor_client.post(url)
    token.refresh_from_db()
    first = token.revoked_at

    assert editor_client.post(url).status_code == 302
    token.refresh_from_db()
    assert token.revoked_at == first
    assert _audit(token).count() == 1


def test_revoke_access(client_for, match):
    mint_editor_token(match)
    url = _url("match_referee_app_revoke", match)
    assert_access(client_for, url, method="post", anon=404, viewer=404, editor=302, host=302)
    assert_access(client_for, url, method="get", editor=405)


@pytest.mark.parametrize(
    ("kill", "shown"),
    [
        (None, True),
        ("consumed", True),
        ("revoked", False),
        ("expired", False),
        ("no_token", False),
    ],
)
def test_revoke_button_offered_while_an_unrevoked_unexpired_token_exists(
    editor_client, match, kill, shown
):
    if kill != "no_token":
        token = mint_editor_token(match)[0]
        field = {
            "consumed": {"consumed_at": timezone.now()},
            "revoked": {"revoked_at": timezone.now()},
            "expired": {"expires_at": timezone.now() - dt.timedelta(minutes=1)},
            None: {},
        }[kill]
        MatchCapabilityToken.objects.filter(pk=token.pk).update(**field)

    resp = editor_client.get(_url("match_edit", match))

    assert resp.status_code == 200
    assert (_url("match_referee_app_revoke", match).encode() in resp.content) is shown


def test_revoke_button_survives_a_form_error_rerender(editor_client, match):
    mint_editor_token(match)
    resp = editor_client.post(
        _url("match_edit", match),
        {"version": match.version, "status": Match.Status.COMPLETED, "home_goals": ""},
    )
    assert resp.status_code == 200
    assert _url("match_referee_app_revoke", match).encode() in resp.content
