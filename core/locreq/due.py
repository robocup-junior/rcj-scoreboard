"""The day by which the lists are due, and which leagues have marked theirs complete.

The organizers set one day for the whole tournament; it is kept on the top level
(``ReqNode.due_on``). A league can still change its list after it.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from zoneinfo import ZoneInfo

from django.utils import timezone


@dataclass(frozen=True)
class Due:
    on: date
    #: Days until ``on`` in the tournament's zone; 0 on the day, negative after it.
    days_left: int

    @classmethod
    def of(cls, tree, now=None) -> Due | None:
        """The due day of ``tree``'s tournament; None while the organizers have set none."""
        root = tree.root
        if root is None or root.due_on is None:
            return None
        zone = ZoneInfo(tree.tournament.timezone)
        today = (now or timezone.now()).astimezone(zone).date()
        return cls(root.due_on, (root.due_on - today).days)

    @property
    def when(self) -> str:
        """``12 days left``, ``today`` or ``3 days ago``."""
        days = abs(self.days_left)
        if not days:
            return "today"
        return f"{days} day{'' if days == 1 else 's'} " + ("left" if self.days_left > 0 else "ago")
