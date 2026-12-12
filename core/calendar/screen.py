"""The venue screen rotates through the next slots on the read-only calendar."""

from itertools import batched, zip_longest

from core.calendar.feed import minutes
from core.calendar.page import hhmm, list_days
from core.models import TeamEvent

ROWS = 5


def _interview_details(data, days):
    """Use the team names and league from the public snapshot. The interview scheduler
    usually includes the teams in the title already, a manually named slot might not."""
    teams = {team["id"]: team for team in data["teams"]}
    leagues = {league["id"]: league["abbrev"] for league in data["leagues"]}
    for day in days:
        for row in day["rows"]:
            if row["data"]["kind"] != TeamEvent.Kind.INTERVIEW:
                continue
            group = [teams[pk] for pk in row["scope"]["teams"] if pk in teams]
            if len(group) == 1 and group[0]["name"] not in row["title"]:
                row["title"] += f" · {group[0]['name']}"
            codes = {leagues[t["league"]] for t in group}
            if len(codes) == 1:
                row["league"] = codes.pop()


def _pages(days, now, interviews):
    """Use the next day with slots for this panel. Include ties at the bottom of the screen
    so a team never misses its slot just because a sixth field starts at the same time."""
    today = now.date().isoformat()
    for day in days:
        date = day["day"]["date"]
        if date < today:
            continue
        rows = []
        for row in day["rows"]:
            item = row["data"]
            if date == today and row["end"] <= minutes(now):
                continue
            if (item["kind"] == TeamEvent.Kind.INTERVIEW) != interviews or item.get("result"):
                continue
            if len(rows) >= ROWS and row["start"] > rows[-1]["start"]:
                break
            rows.append(
                {
                    "start": row["start"],
                    "time": hhmm(row["start"]),
                    "title": row["title"] if row["kind"] == "event" else row["detail"],
                    "label": row.get("league") or row["detail"],
                    "where": row["where"],
                }
            )
        if rows:
            # Group interviews can name several teams. Leave room for wrapping on a 16:9 TV.
            size = 3 if any(len(row["title"]) > 60 for row in rows) else ROWS
            return [
                {
                    "title": "Interviews" if interviews else "Schedule",
                    "day": day["day"]["short"],
                    "rows": batch,
                }
                for batch in batched(rows, size, strict=False)
            ]
    return []


def slides(data, now, panel):
    """Interleave busy panels. Skip a panel with nothing left to show."""
    days = list_days(data)
    _interview_details(data, days)
    schedule = _pages(days, now, False) if panel != "interviews" else []
    interviews = _pages(days, now, True) if panel != "schedule" else []
    return [page for pair in zip_longest(schedule, interviews) for page in pair if page]
