"""Match-scoped authorisation (``core.scopes`` stays tournament-wide and soccer-agnostic)."""

from core.scopes import can_enter_results
from soccer.models import MatchReferee


def can_edit_match(user_or_token, match) -> bool:
    """Tournament editors, plus an active referee assigned to *this* match."""
    if can_enter_results(user_or_token, match.stage.league.tournament):
        return True
    # is_active (not is_authenticated, which stays True for deactivated accounts)
    # so a banned account and AnonymousUser both fail closed.
    if not getattr(user_or_token, "is_active", False):
        return False
    return MatchReferee.objects.filter(
        match=match, referee__user=user_or_token, referee__active=True
    ).exists()
