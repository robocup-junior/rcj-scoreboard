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
    - a referee **assigned to this specific match** (any role), scoped
      to the one match. An assignment to a different match — even in the
      same tournament — grants nothing here.

    Reopening a terminal match stays host-only (gated separately by
    ``can_edit_tournament`` inside the view), so widening edit access to
    assigned referees does not let them reopen finished matches.
    """
    tournament = match.stage.league.tournament
    if can_enter_results(user_or_token, tournament):
        return True
    # Referee accounts are ordinary authenticated users; a capability
    # token (future #32) is not a session principal and never reaches
    # this branch, so a plain ``is_authenticated`` gate is sufficient.
    if not getattr(user_or_token, "is_authenticated", False):
        return False
    return MatchReferee.objects.filter(match=match, referee__user=user_or_token).exists()
