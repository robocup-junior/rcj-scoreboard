"""Inspection notices at the table (#403, #379): the "tell the team ..." lines of a checklist.

A notice is an item of kind ``notice`` on the league's checklist. The match page and the referee
payload ask here.
"""

from __future__ import annotations


def notices_for_league(league) -> list[str]:
    """The texts of the active notices of the checklist ``league``'s robots are checked
    against, in order (none while the league has no checklist)."""
    from soccer.inspection_checklists import checklist_for

    checklist = checklist_for(league)
    if checklist is None:
        return []
    return [item.label for item in checklist.active_items() if item.kind == "notice"]
