"""Shared setup for the token-authenticated referee API tests."""

import datetime as dt

from django.urls import reverse

from soccer.models import MatchCapabilityToken
from tests.helpers import make_scorer


def mint_scorer_token(match):
    """``(token, raw, scorer)`` minted by a fresh scorer of ``match``'s tournament."""
    scorer = make_scorer(match.stage.league.tournament)
    token, raw = MatchCapabilityToken.mint(
        match=match, created_by=scorer, ttl=dt.timedelta(hours=3)
    )
    return token, raw, scorer


def make_submit(client, match, minted):
    """``send(**fields)``: POST a 2:1 result under key ``k1`` at the match's in-memory version
    with the minted bearer token; kwargs override the body."""

    def send(**fields):
        body = {
            "home_goals": 2,
            "away_goals": 1,
            "version": match.version,
            "idempotency_key": "k1",
            **fields,
        }
        return client.post(
            reverse("soccer_api:match_result"),
            data=body,
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {minted[1]}",
        )

    send.client = client
    return send
