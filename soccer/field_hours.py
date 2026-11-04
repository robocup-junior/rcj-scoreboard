"""Field opening hours for a league, per day, for pages that place or shift matches (W-9)."""

from __future__ import annotations

import datetime

from core.models import Field
from core.numbering import natural_name_key


def field_hours(league) -> dict:
    """``{"days": [date, ...], "rows": [(field, [text per day])]}``: "09:20-12:40" or "closed".

    Only the days a field has any opening hours on are listed; fields the league may not use
    are left out.
    """
    fields = list(Field.usable_by(league).prefetch_related("availability"))
    fields.sort(key=natural_name_key)
    days = sorted({w.date for f in fields for w in f.availability.all()})
    rows = []
    for field in fields:
        by_day: dict[datetime.date, list[str]] = {}
        for window in sorted(field.availability.all(), key=lambda w: (w.date, w.starts_at)):
            by_day.setdefault(window.date, []).append(
                f"{window.starts_at:%H:%M}-{window.ends_at:%H:%M}"
            )
        rows.append((field, [", ".join(by_day[d]) if d in by_day else "closed" for d in days]))
    return {"days": days, "rows": rows}
