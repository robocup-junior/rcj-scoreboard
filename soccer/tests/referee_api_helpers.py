"""Shared setup for the token-authenticated referee API tests."""

import datetime as dt

from soccer.models import MatchCapabilityToken
from tests.helpers import make_scorer


def mint_scorer_token(match):
    """``(token, raw, scorer)`` minted by a fresh scorer of ``match``'s tournament."""
    scorer = make_scorer(match.stage.league.tournament)
    token, raw = MatchCapabilityToken.mint(
        match=match, created_by=scorer, ttl=dt.timedelta(hours=3)
    )
    return token, raw, scorer
