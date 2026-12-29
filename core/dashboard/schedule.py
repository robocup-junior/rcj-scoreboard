"""The Schedule section: one day in hours while the tournament runs, the weeks up to it before,
and a digest of each day afterwards. Matches, runs and calendar items show their published times
and only what the public schedule shows (``core.calendar.public.public_items``)."""

from collections import defaultdict
from datetime import date, datetime, time, timedelta

from core.calendar.page import event_days, hhmm, list_days
from core.calendar.public import public_items
from core.models import TeamEvent, tournament_tz
from core.roles import SPORTS_ORDERED, Cap
from core.team_events.display import public_events
from documents.models import Document

INTERVIEWS, ITEMS = "interview", "items"
NOUNS = {
    "match": ("match", "matches"),
    "run": ("run", "runs"),
    "interview": ("interview", "interviews"),
}


def _public_days(tournament):
    data = public_items(tournament)
    return data, {d["day"]["date"]: d for d in list_days(data)}


def _grouped(items) -> list:
    """``items`` of one hour and column, two or more of a kind (a league stage's matches or
    runs, the interviews) as one entry to unfold. What is on now stays listed by itself."""
    groups = defaultdict(list)
    for item in items:
        alone = item["state"] == "now" or item["group"] is None
        groups[id(item) if alone else (item["group"], item["state"])].append(item)
    out = []
    for rows in groups.values():
        first, last = rows[0], rows[-1]
        if len(rows) == 1:
            out.append(first)
            continue
        out.append(
            {
                "rows": rows,
                "time": first["time"],
                "last": last["time"] if last["time"] != first["time"] else "",
                "league": first["league"],
                "title": f"{len(rows)} {first['noun'][1]}",
                "state": first["state"],
            }
        )
    return out


def day_view(tournament, *, requested: str, now) -> dict:
    """The day ``requested`` (``?day=``; today for anything that is not a tournament day) as
    bands of hours with one column per kind; today's past hours are apart, to be folded."""
    tz = tournament_tz(tournament)
    local = now.astimezone(tz)
    today = local.date()
    days = event_days(tournament)
    day = next((d for d in days if d.isoformat() == requested), today)
    data, listed = _public_days(tournament)
    shown = listed[day.isoformat()]
    now_min = local.hour * 60 + local.minute if day == today else None
    sports = {lg["id"]: lg["discipline"] for lg in data["leagues"]}
    cells = defaultdict(list)  # (hour, started) -> [(column, item)]
    for row in shown["rows"]:
        source = row["data"]
        if row["kind"] == "event":
            column = INTERVIEWS if source["kind"] == TeamEvent.Kind.INTERVIEW else ITEMS
        else:
            column = sports[source["league"]]
        item = {
            "time": hhmm(row["start"]),
            "end": hhmm(row["end"]) if row["kind"] == "event" else "",
            "league": row.get("league", ""),
            "title": row["title"],
            "detail": row["detail"],
            "result": source.get("result", ""),
            "where": row["where"],
            "state": "",
            # What it is grouped by; None: a calendar item, always listed by itself.
            "group": column if column == INTERVIEWS else source.get("groupKey"),
            "noun": NOUNS.get(source["kind"]),
        }
        hour = row["start"] // 60
        if day < today or (now_min is not None and row["end"] <= now_min):
            item["state"] = "over"
        elif now_min is not None:
            if row["start"] <= now_min:
                item["state"] = "now"
            hour = max(hour, now_min // 60)  # still running: shown with the current hour
        started = now_min is not None and row["start"] <= now_min
        cells[hour, started].append((column, item))

    present = {column for found in cells.values() for column, _ in found}
    columns = [(sport.value, sport.label) for sport in SPORTS_ORDERED]
    columns += [(INTERVIEWS, "Interviews"), (ITEMS, "Calendar items")]
    columns = [(key, label) for key, label in columns if key in present]

    def cell_row(found):
        return [
            {"label": label, "items": _grouped(i for column, i in found if column == key)}
            for key, label in columns
        ]

    past, bands = [], []
    if cells:
        hours = {hour for hour, _ in cells}
        hours = set(range(min(hours), max(hours) + 1))
        current = None if now_min is None else now_min // 60
        if current is not None:
            hours.add(current)
        for hour in sorted(hours):
            label = hhmm(hour * 60)
            if hour == current:
                started, coming = cells[hour, True], cells[hour, False]
                bands.append({"hour": label, "cells": cell_row(started)})
                bands.append({"now": f"{local:%H:%M %Z}"})
                if coming:
                    bands.append({"hour": "", "cells": cell_row(coming)})
                continue
            found = cells[hour, True] + cells[hour, False]
            into = past if current is not None and hour < current else bands
            if not found and into and into[-1].get("empty"):
                # A run of empty hours is one row.
                into[-1]["until"] = hhmm((hour + 1) * 60)
                continue
            into.append({"hour": label, "cells": cell_row(found), "empty": not found})
    return {
        "days": [{"date": d, "selected": d == day, "today": d == today} for d in days],
        "day": day,
        "zone": shown["day"]["zone"],
        "columns": [label for _, label in columns],
        "past": past,
        "past_hours": f"{past[0]['hour']} to {hhmm(local.hour * 60)}" if past else "",
        "bands": bands,
    }


def _monday(day: date) -> date:
    return day - timedelta(days=day.weekday())


def weeks_view(tournament, *, staff, leagues, todos, now) -> dict:
    """One row per week from this one to the start of the tournament with what is due in it:
    document deadlines, open to-do due dates, calendar items before the event and the start.
    Weeks with nothing are merged. Passed deadlines and items are apart, to be folded."""
    tz = tournament_tz(tournament)
    local = now.astimezone(tz)
    today = local.date()
    weeks = defaultdict(list)  # Monday -> entries
    past = []

    def add(day, sort, entry, *, over=False):
        if over:
            past.append((sort, entry))
        elif day <= tournament.start_date:
            weeks[_monday(max(day, today))].append((sort, entry))

    documents = defaultdict(list)  # (name, deadline, zone) -> [(league code, document)]
    configured = [lg for lg in leagues if Cap.DOCS_CONFIGURE in staff.caps(lg)]
    for document in (
        Document.objects.on()
        .filter(league__in=configured, default_deadline__isnull=False)
        .select_related("league")
        .order_by("league__order", "league__name")
    ):
        key = document.name, document.default_deadline, document.deadline_zone
        documents[key].append((document.league.abbrev, document))
    for (name, deadline, _zone), found in documents.items():
        codes = ", ".join(code for code, _ in found)
        entry = {"text": f"{name} deadline ({codes})", "deadline": found[0][1]}
        add(deadline.astimezone(tz).date(), deadline, entry, over=deadline < now)

    due = defaultdict(list)  # (date, overdue) -> open to-dos
    for item in todos:
        if item.due is not None:
            day = item.due.astimezone(tz).date()
            due[max(day, today), day < today].append(item)
    for (day, overdue), found in due.items():
        first = found[0]
        many = len(found) > 1
        entry = {
            "text": f"{len(found)} to-dos due" if many else first.title,
            "when": "Overdue" if overdue else f"{day:%a} {day.day} {day:%b}",
            "url": "#todo-dashboard" if many else first.url if first.actionable_by(staff) else None,
        }
        add(day, datetime.combine(day, time.min, tzinfo=tz), entry)

    for event in public_events(tournament):
        starts = event.starts_at.astimezone(tz)
        if starts.date() >= tournament.start_date:
            continue
        entry = {"text": event.name, "when": f"{starts:%a} {starts.day} {starts:%b %H:%M %Z}"}
        add(starts.date(), starts, entry, over=event.ends_at <= now)

    start, end = tournament.start_date, tournament.end_date
    runs_to = f", runs to {end:%a} {end.day} {end:%b}" if end != start else ""
    add(
        start,
        datetime.combine(start, time.min, tzinfo=tz),
        {
            "text": f"Tournament starts{runs_to}",
            "when": f"{start:%a} {start.day} {start:%b}",
            "start": True,
        },
    )

    rows = []
    monday = _monday(today)
    while monday <= _monday(start):
        entries = [entry for _, entry in sorted(weeks[monday], key=lambda pair: pair[0])]
        # This week keeps a row of its own.
        if not entries and rows and not (rows[-1]["entries"] or rows[-1]["current"]):
            rows[-1]["last"] = monday
        else:
            rows.append(
                {
                    "first": monday,
                    "last": monday,
                    "entries": entries,
                    "current": monday == _monday(today),
                }
            )
        monday += timedelta(weeks=1)
    return {
        "weeks": rows,
        "past": [entry for _, entry in sorted(past, key=lambda pair: pair[0])],
        "zone": tournament.timezone,
    }


def digest(tournament) -> dict:
    """Per tournament day: the calendar items by name, matches, runs and interviews as counts."""
    data, listed = _public_days(tournament)
    days = []
    for day in event_days(tournament):
        shown = listed[day.isoformat()]
        items, counts = [], defaultdict(int)
        for row in shown["rows"]:
            if row["kind"] != "event":
                counts[row["kind"]] += 1
            elif row["data"]["kind"] == TeamEvent.Kind.INTERVIEW:
                counts["interview"] += 1
            else:
                items.append({"time": hhmm(row["start"]), "name": row["title"]})
        lines = [
            f"{counts[kind]} {one if counts[kind] == 1 else many}"
            for kind, (one, many) in NOUNS.items()
            if counts[kind]
        ]
        days.append({"date": day, "zone": shown["day"]["zone"], "items": items, "counts": lines})
    return {"days": days, "zone": data["tz"]}
