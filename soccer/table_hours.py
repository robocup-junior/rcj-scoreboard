"""Table opening hours for a league, per day, for pages that place or shift matches (W-9)."""

from __future__ import annotations

import datetime

from core.calendar.hours import TournamentHours, tournament_days
from core.models import Field
from core.numbering import natural_name_key


def table_hours(league) -> dict:
    """``{"days": [date, ...], "rows": [(field, [text per day])]}``: "09:20-12:40" or "closed".

    The hours are the effective ones (``core.calendar.hours``) inside the league's own hours, as
    auto-placement reads them. Only the days some table has hours on are listed; tables the
    league may not use are left out.
    """
    tournament = league.tournament
    fields = sorted(Field.usable_by(league), key=natural_name_key)
    hours = TournamentHours(tournament, fields)
    by_table: dict[int, dict[datetime.date, str]] = {}
    for field in fields:
        for day in tournament_days(tournament):
            windows = hours.placement(field, league, day)
            if windows:
                by_table.setdefault(field.pk, {})[day] = ", ".join(
                    f"{start:%H:%M}-{end:%H:%M}" for start, end in windows
                )
    days = sorted({day for texts in by_table.values() for day in texts})
    rows = [
        (field, [by_table.get(field.pk, {}).get(d, "closed") for d in days]) for field in fields
    ]
    return {"days": days, "rows": rows}
