"""Revoking a match's referee-app links from the match edit page."""

import datetime as dt

import pytest
from auditlog.models import LogEntry
from django.utils import timezone

from soccer.models import Match, MatchCapabilityToken
from soccer.tests.audit_helpers import log_entries
from soccer.tests.referee_api_helpers import mint_scorer_token
from tests.facets import scenario
from tests.helpers import url

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]


def _audit(token):
    return log_entries(token)


def facet_post_revokes_live_and_consumed_tokens_skips_expired_and_audits(
    scorer_client, scorer, match
):
    live, raw = mint_scorer_token(match)[:2]
    consumed = mint_scorer_token(match)[0]
    expired = mint_scorer_token(match)[0]
    MatchCapabilityToken.objects.filter(pk=consumed.pk).update(consumed_at=timezone.now())
    MatchCapabilityToken.objects.filter(pk=expired.pk).update(
        expires_at=timezone.now() - dt.timedelta(minutes=1)
    )

    resp = scorer_client.post(url("soccer:match_referee_app_revoke", match))

    assert resp.status_code == 302
    assert resp["Location"] == url("soccer:match_edit", match)
    for token in (live, consumed, expired):
        token.refresh_from_db()
    assert live.revoked_at is not None and consumed.revoked_at is not None
    assert expired.revoked_at is None
    entry = _audit(live).get()
    assert (entry.actor_id, entry.action) == (scorer.pk, LogEntry.Action.UPDATE)
    assert "revoked_at" in entry.changes_dict
    assert not _audit(expired).exists()
    # The revoked link no longer authenticates.
    detail = scorer_client.get(url("soccer_api:match_detail"), HTTP_AUTHORIZATION=f"Bearer {raw}")
    assert detail.status_code == 401


def facet_revoke_is_idempotent(scorer_client, match):
    token = mint_scorer_token(match)[0]
    address = url("soccer:match_referee_app_revoke", match)
    scorer_client.post(address)
    token.refresh_from_db()
    first = token.revoked_at

    assert scorer_client.post(address).status_code == 302
    token.refresh_from_db()
    assert token.revoked_at == first
    assert _audit(token).count() == 1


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
def facet_revoke_button_offered_while_an_unrevoked_unexpired_token_exists(
    scorer_client, match, kill, shown
):
    if kill != "no_token":
        token = mint_scorer_token(match)[0]
        field = {
            "consumed": {"consumed_at": timezone.now()},
            "revoked": {"revoked_at": timezone.now()},
            "expired": {"expires_at": timezone.now() - dt.timedelta(minutes=1)},
            None: {},
        }[kill]
        MatchCapabilityToken.objects.filter(pk=token.pk).update(**field)

    resp = scorer_client.get(url("soccer:match_edit", match))

    assert resp.status_code == 200
    assert (url("soccer:match_referee_app_revoke", match).encode() in resp.content) is shown


def facet_revoke_button_survives_a_form_error_rerender(scorer_client, match):
    mint_scorer_token(match)
    resp = scorer_client.post(
        url("soccer:match_edit", match),
        {"version": match.version, "status": Match.Status.COMPLETED, "home_goals": ""},
    )
    assert resp.status_code == 400
    assert url("soccer:match_referee_app_revoke", match).encode() in resp.content


def facet_edit_page_confirmation_names_links_and_owner(scorer_client, scorer, match):
    mint_scorer_token(match)
    mint_scorer_token(match)
    resp = scorer_client.get(url("soccer:match_edit", match))
    html = resp.content.decode()
    assert "Revoke referee app links" in html
    assert "2 referee app links for this match, created by" in html
    assert "<strong>With:</strong>" in html and "stop working at once" in html


test_scenarios = scenario("match")
