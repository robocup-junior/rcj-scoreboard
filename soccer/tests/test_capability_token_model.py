# soccer/tests/test_capability_token_model.py
import datetime as dt

import pytest
from django.db import IntegrityError
from django.utils import timezone

from core.tests.factories import (
    LeagueFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
    UserFactory,
)
from soccer.models import MatchCapabilityToken, ResultSubmission
from soccer.tests.factories import MatchFactory

pytestmark = pytest.mark.django_db


def _match():
    league = LeagueFactory(tournament=TournamentFactory())
    stage = StageFactory(league=league)
    return MatchFactory(
        stage=stage,
        home_team=TeamFactory(league=league),
        away_team=TeamFactory(league=league),
    )


def test_mint_returns_raw_selector_dot_secret_and_stores_only_hash():
    match = _match()
    user = UserFactory()
    token, raw = MatchCapabilityToken.mint(match=match, created_by=user, ttl=dt.timedelta(hours=3))
    selector, _, secret = raw.partition(".")
    assert token.selector == selector
    assert token.verifier_hash != secret  # raw secret never stored
    assert token.verify_secret(secret) is True
    assert token.verify_secret("wrong") is False
    assert token.is_live() is True


def test_revoked_or_expired_token_is_not_live():
    match = _match()
    token, _ = MatchCapabilityToken.mint(
        match=match, created_by=UserFactory(), ttl=dt.timedelta(hours=3)
    )
    token.revoked_at = timezone.now()
    assert token.is_live() is False
    token.revoked_at = None
    token.expires_at = timezone.now() - dt.timedelta(minutes=1)
    assert token.is_live() is False


def test_result_submission_unique_per_token_and_key():
    match = _match()
    token, _ = MatchCapabilityToken.mint(
        match=match, created_by=UserFactory(), ttl=dt.timedelta(hours=3)
    )
    ResultSubmission.objects.create(
        token=token, idempotency_key="k1", request_hash="h", response_status=200, response_body={}
    )
    with pytest.raises(IntegrityError):
        ResultSubmission.objects.create(
            token=token,
            idempotency_key="k1",
            request_hash="h2",
            response_status=200,
            response_body={},
        )
