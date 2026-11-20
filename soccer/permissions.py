"""Match-scoped authorisation (``core.scopes`` stays tournament-wide and soccer-agnostic)."""

from core.models_people import Person
from core.roles import Cap
from core.scopes import can
from soccer.models import MatchReferee


def can_edit_match(user_or_token, match) -> bool:
    """Result staff, plus an active referee assigned to *this* match."""
    if can(
        user_or_token, match.stage.league.tournament, Cap.RESULTS_ENTER, league=match.stage.league
    ):
        return True
    # is_active, not is_authenticated (True for deactivated accounts): both fail closed.
    if not getattr(user_or_token, "is_active", False):
        return False
    return MatchReferee.objects.filter(
        match=match,
        referee__person__user=user_or_token,
        referee__person__status=Person.Status.APPROVED,
        referee__active=True,
    ).exists()
