"""Match-scoped authorisation for soccer.

``core.scopes`` is the single source of truth for *tournament-wide*
permissions and is deliberately kept pure (it imports only
``core.models``). Editing rights that hinge on a *specific* match —
notably "a referee may edit the match they are assigned to" — reference
``soccer.MatchReferee``, so they live here, one layer up, where soccer
is free to depend on ``core.scopes``.
"""

from core.scopes import can_enter_results
from soccer.models import MatchReferee


def can_edit_match(user_or_token, match) -> bool:
    """True if the caller may edit THIS match.

    Two independent grants:

    - a tournament editor (site / region admin, host, or editor) via
      :func:`core.scopes.can_enter_results` — tournament-wide, unchanged;
    - an **active** referee **assigned to this specific match** (any
      role), scoped to the one match. An assignment to a different match
      — even in the same tournament — grants nothing here, and a referee
      withdrawn via ``Referee.active=False`` loses access.

    Reopening a terminal match stays host-only (gated separately by
    ``can_edit_tournament`` inside the view), so widening edit access to
    assigned referees does not let them reopen finished matches.
    """
    tournament = match.stage.league.tournament
    if can_enter_results(user_or_token, tournament):
        return True
    # Fail closed on inactive/anonymous principals so both grants agree on who
    # counts as a principal: can_enter_results (via _resolve_principal) already
    # treats an inactive User as anonymous. Gate on ``is_active`` — NOT
    # ``is_authenticated``, which Django returns True for even a deactivated
    # account — so a banned referee account cannot pass the referee branch, and
    # AnonymousUser (is_active is always False) is rejected here too.
    if not getattr(user_or_token, "is_active", False):
        return False
    # referee__active mirrors MatchReferee.clean's assignment-time check:
    # Referee.active is the documented switch a host toggles to withdraw a
    # referee mid-tournament, so flipping it revokes edit access (and, via the
    # capability-token auth re-check, any live app tokens) without needing to
    # delete the assignment rows.
    return MatchReferee.objects.filter(
        match=match, referee__user=user_or_token, referee__active=True
    ).exists()
