"""Shared setup for the token-authenticated referee API tests."""

import datetime as dt

from core.tests.factories import TournamentMembershipFactory, UserFactory
from soccer.models import MatchCapabilityToken


def mint_editor_token(match):
    """``(token, raw, editor)`` minted by a fresh editor of ``match``'s tournament."""
    editor = UserFactory()
    TournamentMembershipFactory(
        user=editor, tournament=match.stage.league.tournament, role="editor"
    )
    token, raw = MatchCapabilityToken.mint(
        match=match, created_by=editor, ttl=dt.timedelta(hours=3)
    )
    return token, raw, editor
