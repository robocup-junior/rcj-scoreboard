import datetime as dt

import pytest
from django.db import IntegrityError, transaction
from django.test import RequestFactory
from django.utils import timezone

from core.models import RoleAssignment
from soccer.api.auth import authenticate_capability_token
from soccer.models import ResultSubmission
from soccer.tests.factories import MatchFactory
from soccer.tests.referee_api_helpers import mint_scorer_token
from tests.world import module_world

pytestmark = pytest.mark.django_db


def _mint():
    return mint_scorer_token(MatchFactory())


minted = module_world(_mint)


def _auth(header):
    return authenticate_capability_token(RequestFactory().get("/", HTTP_AUTHORIZATION=header))


@pytest.mark.sweep
def test_mint_stores_only_the_secret_hash(minted):
    token, raw, _ = minted
    selector, _, secret = raw.partition(".")
    assert token.selector == selector
    assert token.verifier_hash != secret
    assert token.verify_secret(secret) is True
    assert token.verify_secret("wrong") is False
    assert token.is_live() is True


@pytest.mark.sweep
def test_result_submission_unique_per_token_and_key(minted):
    token = minted[0]
    ResultSubmission.objects.create(
        token=token, idempotency_key="k1", request_hash="h", response_status=200, response_body={}
    )
    # A savepoint keeps the test's transaction usable: the audit guard queries after the test.
    with pytest.raises(IntegrityError), transaction.atomic():
        ResultSubmission.objects.create(
            token=token,
            idempotency_key="k1",
            request_hash="h2",
            response_status=200,
            response_body={},
        )


@pytest.mark.sweep
def test_valid_token_authenticates(minted):
    token, raw, _ = minted
    assert _auth(f"Bearer {raw}").pk == token.pk


@pytest.mark.sweep
def test_consumed_token_still_authenticates(minted):
    # Replays re-authenticate to fetch the stored reply; single-use is enforced by the view.
    token, raw, _ = minted
    token.consumed_at = timezone.now()
    token.save(update_fields=["consumed_at"])
    assert _auth(f"Bearer {raw}") is not None


@pytest.mark.parametrize("header", ["Bearer nodothere"])
def test_malformed_headers_fail(header):
    assert _auth(header) is None


@pytest.mark.sweep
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
    RoleAssignment.objects.filter(person__user=scorer).delete()
    assert _auth(f"Bearer {raw}") is None


def test_deactivated_minter_fails(minted):
    _token, raw, scorer = minted
    scorer.is_active = False
    scorer.save(update_fields=["is_active"])
    assert _auth(f"Bearer {raw}") is None
