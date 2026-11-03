"""Host-added inspection notices at the table (#403, #379).

Notices ("tell the team ...") are written by the hosts on the inspection items page and live
on #448's ``InspectionCustomItem`` (``kind="notice"``). This module is the one seam to them:
the match page and the referee payload ask here. Until #448 is merged the model does not
exist and every answer is empty; nothing else changes when it lands.
"""

from __future__ import annotations


def _checklist_for():
    try:
        from soccer.inspection_custom import checklist_for  # added by #448
    except ImportError:
        return None
    return checklist_for


def notices_for_league(league) -> list[str]:
    """The texts of the active notices for ``league``'s inspection checklist, in order."""
    checklist_for = _checklist_for()
    profile = getattr(league, "inspection_profile", None)
    if checklist_for is None or profile is None:
        return []
    _criteria, notices = checklist_for(league, profile.category)
    return [notice.label for notice in notices]
