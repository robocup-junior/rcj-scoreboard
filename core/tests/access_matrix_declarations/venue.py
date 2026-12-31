"""The access matrix part for the venue requirements (#858): what the leagues need at the venue,
the order list and the set-up page.

The pages open for the organizers and for the editors of a level or league.
Editors are entered by hand on the set-up page and the world enters none, so of the world's
callers only the organizers get in.
"""

from __future__ import annotations

from core.roles import Cap
from core.tests.access_matrix_declarations.vocabulary import CapabilityRule, Rule, holds


def _organizer(caller, world):
    return holds(caller, Cap.TOURNAMENT_VOLUNTEERS_MANAGE, None)


_READS = Rule(
    allows=_organizer,
    why="organizers, and editors of any part of the list (core.locreq.views.VenueMixin)",
)
# The lines, the team numbers and the competition areas of a league belong to its editors: an
# organizer reads them and is refused the change until entered as an editor.
_EDITORS = Rule(
    allows=_organizer,
    why="past the page's gate only an editor of the league changes its list (may_write)",
    assigned_only=True,
)

CAPABILITIES = {
    name: CapabilityRule(Cap.TOURNAMENT_VOLUNTEERS_MANAGE, None)
    for name in (
        "tournament:locreq_setup",
        "tournament:locreq_item_add",
        "tournament:locreq_item_edit",
        "tournament:locreq_type_add",
        "tournament:locreq_type_edit",
    )
}

EXCEPTIONS = {
    "tournament:locreq": _READS,
    "tournament:locreq_node": _READS,
    "tournament:locreq_last_year": _READS,
    # Everyone who gets in reads the order list; the ticks are the organizers' (may_write).
    "tournament:locreq_order": _READS,
    # The world's node is a league: the organizers build levels and leagues.
    "tournament:locreq_node_edit": _READS,
    "tournament:locreq_node_delete": _READS,
    # The mark that a league's list is complete: its editors and the organizers set it.
    "tournament:locreq_complete": _READS,
    # Below a league the new node is a competition area.
    "tournament:locreq_node_add": _EDITORS,
    "tournament:locreq_difference": _EDITORS,
    "tournament:locreq_line_add": _EDITORS,
    "tournament:locreq_line_edit": _EDITORS,
    "tournament:locreq_line_delete": _EDITORS,
    "tournament:locreq_teams_add": _EDITORS,
    "tournament:locreq_teams_edit": _EDITORS,
    "tournament:locreq_teams_delete": _EDITORS,
}

# A tick names the row of the order list it is for.
EMPTY_POST_404 = frozenset({"tournament:locreq_order"})
