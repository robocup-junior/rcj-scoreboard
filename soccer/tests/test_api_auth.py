import datetime as dt

import pytest
from django.test import RequestFactory
from django.utils import timezone

from core.models import StaffGrant
from soccer.api.auth import authenticate_capability_token
from soccer.tests.factories import MatchFactory
from soccer.tests.referee_api_helpers import mint_scorer_token

pytestmark = pytest.mark.django_db


@pytest.fixture
def minted():
    return mint_scorer_token(MatchFactory())


def _auth(header):
    return authenticate_capability_token(RequestFactory().get("/", HTTP_AUTHORIZATION=header))


def test_wrong_secret_fails(minted):
    selector = minted[1].split(".")[0]
    assert _auth(f"Bearer {selector}.wrongsecret") is None


@pytest.mark.parametrize(
    "field, value",
    [
        ("expires_at", timezone.now() - dt.timedelta(minutes=1)),
        ("revoked_at", timezone.now()),
    ],
)
def test_expired_or_revoked_token_fails(minted, field, value):
    token, raw, _ = minted
    setattr(token, field, value)
    token.save(update_fields=[field])
    assert token.is_live() is False
    assert _auth(f"Bearer {raw}") is None


def test_minter_losing_scoring_rights_fails(minted):
    _token, raw, scorer = minted
    StaffGrant.objects.filter(user=scorer).delete()
    assert _auth(f"Bearer {raw}") is None


def test_deactivated_minter_fails(minted):
    _token, raw, scorer = minted
    scorer.is_active = False
    scorer.save(update_fields=["is_active"])
    assert _auth(f"Bearer {raw}") is None
