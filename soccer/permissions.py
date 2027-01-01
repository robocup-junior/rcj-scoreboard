"""Match-scoped authorisation (``core.scopes`` stays tournament-wide and soccer-agnostic)."""

from core.people.models import Person
from core.roles import Cap
from core.scopes import can
from soccer.models import MatchReferee


def can_edit_match(user_or_token, match) -> bool:
    """Result staff, plus an active referee assigned to *this* match."""
    if can(
        user_or_token, match.stage.league.tournament, Cap.RESULTS_ENTER, league=match.stage.league
    ):
        return True
    return is_match_referee(user_or_token, match)


def active_assignments(user):
    """The match assignments ``user`` may act on: approved and active referee, active account."""
    # is_active, not is_authenticated (True for deactivated accounts): both fail closed.
    if not getattr(user, "is_active", False):
        return MatchReferee.objects.none()
    return MatchReferee.objects.filter(
        referee__person__user=user,
        referee__person__status=Person.Status.APPROVED,
        referee__active=True,
    )


def is_match_referee(user, match) -> bool:
    """An active referee assigned to *this* match."""
    return active_assignments(user).filter(match=match).exists()
