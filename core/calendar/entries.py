"""One shape for a match or a Rescue run on the schedule.

Each sport builds it from its own row (``soccer.calendar.entries``, ``rescue.calendar_feed``); the
staff calendar, the read-only calendar, a team's schedule and the calendar feeds show it.
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass
from typing import Any

from core.models import Field


@dataclass(frozen=True)
class ScheduleEntry:
    kind: str  # "match" or "run"
    pk: int
    code: str  # what its card is called
    title: str  # "Soccer", "Rescue run 3": what a team's page calls it (``title_for``)
    summary: str  # its line in a calendar feed
    stage: Any  # the ``Stage``, with its league
    group_key: str  # the round it belongs to, and its name with the league and stage
    group: str
    round: str  # the round as a team's page names it
    home: str  # the sides as teams and the public see them; a run has one
    away: str
    home_team_id: int | None
    away_team_id: int | None
    start: datetime.datetime | None  # ``None``: no time yet
    length: datetime.timedelta
    field: Field | None
    done: bool  # over: played, or it will not be
    cancelled: bool = False
    result: str = ""

    @property
    def key(self) -> str:
        """Stable across every feed: subscribers' calendars know the item by it."""
        return f"{self.kind}-{self.pk}"

    @property
    def end(self) -> datetime.datetime | None:
        return self.start and self.start + self.length

    @property
    def minutes(self) -> int:
        return int(self.length.total_seconds() // 60)

    @property
    def location(self) -> str:
        return self.field.name if self.field else ""

    def title_for(self, team) -> str:
        """The title on the pages of ``team``, one of its sides: a match names the opponent."""
        if not self.away:
            return self.title
        return f"{self.title} vs {self.away if self.home_team_id == team.pk else self.home}"

    def card(self) -> dict:
        """The keys ``static/js/calendar_app.js`` reads of what it is; ``slot`` has where it is."""
        return {
            "id": self.pk,
            "kind": self.kind,
            "code": self.code,
            "league": self.stage.league_id,
            "stage": self.stage.pk,
            "group": self.group,
            "groupKey": self.group_key,
            "home": self.home,
            "away": self.away,
            "homeTeam": self.home_team_id,
            "awayTeam": self.away_team_id,
        }

    def slot(self, ctx) -> dict:
        """The card's place on the grid, in the zone of ``ctx`` (``core.calendar.feed.FeedContext``)."""
        start = ctx.local(self.start)
        return {
            "day": start.date().isoformat(),
            "start": start.hour * 60 + start.minute,
            "table": self.field and self.field.pk,
        }


#: The slot of an item that waits in the calendar's tray.
IN_THE_TRAY = {"day": None, "start": None, "table": None}
