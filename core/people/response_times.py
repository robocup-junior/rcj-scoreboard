"""How soon the organization answers a volunteer: the due time of each volunteer to-do
(``core.people.todo``).

Each kind of to-do has two settings on the tournament, both optional: a number of days after
what started the wait (the application, the veto, the asker's last message, the request, the
change), and a date. When both are set, the sooner one is the due time. When neither is set, the
kind has no due time. A wait that starts on a day of the tournament is due at once, so it shows
as Overdue to everyone who may act on it. A held application is due when its hold ends, whatever
these settings say.

A new kind is one entry in :data:`KINDS` plus its two fields on ``Tournament``
(``todo_<key>_days`` and ``todo_<key>_by``) and their migration; the settings form, the Settings
tab and the due times follow from :data:`KINDS`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time, timedelta, tzinfo

from django.utils.translation import gettext_lazy as _


@dataclass(frozen=True)
class Kind:
    #: The to-do category (``core.people.todo.CATEGORIES``).
    key: str
    #: The row of the settings form.
    label: str
    #: What starts the wait, after the number of days: "days after the veto".
    days_after: str
    #: The days the migration gave every tournament (``Tournament.todo_<key>_days``).
    default_days: int

    @property
    def days_field(self) -> str:
        return f"todo_{self.key}_days"

    @property
    def by_field(self) -> str:
        return f"todo_{self.key}_by"


KINDS = (
    Kind("applications", _("Applications waiting for a decision"), _("days after it was sent"), 3),
    Kind("notices", _("Rejection notices not sent"), _("days after the veto"), 2),
    Kind(
        "enquiries",
        _("Questions waiting for a reply"),
        _("days after the asker's last message"),
        2,
    ),
    Kind("retractions", _("Requests to retract an application"), _("days after the request"), 7),
    Kind(
        "changes",
        _("Accepted volunteers who changed their application"),
        _("days after the change"),
        7,
    ),
)
_BY_KEY = {kind.key: kind for kind in KINDS}


def due(tournament, key: str, since: datetime | None, tz: tzinfo) -> datetime | None:
    """When the to-do of kind ``key`` that started waiting at ``since`` (None: not known) is due
    in ``tournament`` (whose zone is ``tz``), or None for no due time."""
    kind = _BY_KEY[key]
    days = getattr(tournament, kind.days_field)
    by = getattr(tournament, kind.by_field)
    if days is None and by is None:
        return None
    if since is not None and (
        tournament.start_date <= since.astimezone(tz).date() <= tournament.end_date
    ):
        return since
    times = []
    if days is not None and since is not None:
        times.append(since + timedelta(days=days))
    if by is not None:
        times.append(datetime.combine(by, time.min, tzinfo=tz))
    return min(times, default=None)
