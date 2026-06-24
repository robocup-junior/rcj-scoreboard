import datetime as dt

import pytest
from django.test import RequestFactory

from core.models import TournamentMembership
from core.tests.factories import (
    LeagueFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)
from soccer.api.auth import authenticate_capability_token
from soccer.models import MatchCapabilityToken
from soccer.tests.factories import MatchFactory

pytestmark = pytest.mark.django_db


def _editor_token():
    tournament = TournamentFactory()
    league = LeagueFactory(tournament=tournament)
    stage = StageFactory(league=league)
    match = MatchFactory(
        stage=stage,
        home_team=TeamFactory(league=league),
        away_team=TeamFactory(league=league),
    )
    editor = UserFactory()
    TournamentMembershipFactory(
        user=editor, tournament=tournament, role=TournamentMembership.Role.EDITOR
    )
    token, raw = MatchCapabilityToken.mint(
        match=match, created_by=editor, ttl=dt.timedelta(hours=3)
    )
    return token, raw, editor


def _req(raw):
    return RequestFactory().get("/", HTTP_AUTHORIZATION=f"Bearer {raw}")


def test_valid_token_authenticates():
    token, raw, _ = _editor_token()
    assert authenticate_capability_token(_req(raw)).pk == token.pk


@pytest.mark.parametrize("header", ["", "Bearer ", "Bearer nodothere", "Token x.y"])
def test_malformed_headers_return_none(header):
    assert (
        authenticate_capability_token(RequestFactory().get("/", HTTP_AUTHORIZATION=header)) is None
    )


def test_wrong_secret_returns_none():
    _token, raw, _ = _editor_token()
    selector = raw.split(".")[0]
    assert authenticate_capability_token(_req(f"{selector}.wrongsecret")) is None


def test_revoked_membership_after_mint_returns_none():
    _token, raw, editor = _editor_token()
    TournamentMembership.objects.filter(user=editor).delete()
    assert authenticate_capability_token(_req(raw)) is None


def test_inactive_user_returns_none():
    _token, raw, editor = _editor_token()
    editor.is_active = False
    editor.save(update_fields=["is_active"])
    assert authenticate_capability_token(_req(raw)) is None


def test_consumed_token_still_authenticates():
    # A consumed token must STILL pass auth: an idempotent replay of the same
    # submission re-authenticates and returns the stored response. Single-use is
    # enforced downstream (in the result view), not by failing auth here.
    token, raw, _ = _editor_token()
    token.consumed_at = token.expires_at
    token.save(update_fields=["consumed_at"])
    assert authenticate_capability_token(_req(raw)) is not None


def test_expired_token_returns_none():
    # Spec §9: expired tokens fail auth (exercise is_live() via the authenticator).
    token, raw, _ = _editor_token()
    token.expires_at = token.expires_at - dt.timedelta(hours=4)
    token.save(update_fields=["expires_at"])
    assert authenticate_capability_token(_req(raw)) is None


def test_revoked_token_returns_none():
    # Spec §9: revoked tokens fail auth.
    token, raw, _ = _editor_token()
    token.revoked_at = token.expires_at
    token.save(update_fields=["revoked_at"])
    assert authenticate_capability_token(_req(raw)) is None
