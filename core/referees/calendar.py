"""Show by People (P-C9, REF-1 b, #553): the calendar with a column per person who runs
something (referees, judges, interviewers, any seated role), and a "how many referees are
available" view. Referee hours are unchanged: a ``PersonAvailability`` row means the referee
is available then, no row means never. Everything here works on minutes of a day in the
tournament's time zone and on aware windows; the calendar component draws a person as it draws
a location (a column; their matches, runs and calendar items are read-only cards in it).

* ``params``: the query string of the People view (display, league, experience, names);
* ``filter_referees``: league (eligible for any ticked league), experience (the two thresholds the
  planner uses) and name;
* ``day_windows`` / ``availability_blocks``: the windows of a day, and one block wherever the
  count of available referees is constant;
* ``paint_day`` / ``write_day``: painting available joins, painting not available cuts out, and
  rows that cross midnight keep their other days;
* ``build_data``: the calendar's JSON with people as columns.
"""

from __future__ import annotations

import datetime
import hashlib
import itertools
import zoneinfo
from decimal import Decimal

EXPERIENCE_CHOICES = [
    ("any", "Any"),
    ("experienced", "Experienced"),
    ("very", "Very experienced"),
]
MODE_PER, MODE_COUNT = "per", "count"
#: The column of items with an empty seat.
MISSING = "missing"


def params(tournament, get) -> dict:
    """The People view's filters in ``get``: ``mode`` (per person or count), ``league`` and
    ``experience`` (referees), ``referee`` (several: only those referees, and nobody else) and
    ``q`` (a name search, still working in a link)."""
    leagues = {lg.pk for lg in tournament.leagues.all()}
    return {
        "mode": MODE_COUNT if get.get("mode") == MODE_COUNT else MODE_PER,
        "league_ids": [int(v) for v in get.getlist("league") if v.isdigit() and int(v) in leagues],
        "experience": get.get("experience")
        if get.get("experience") in ("experienced", "very")
        else "any",
        "q": get.get("q", "").strip(),
        "only": [int(v) for v in get.getlist("referee") if v.isdigit()] or None,
    }


DAY_MINUTES = 1440
Window = tuple[int, int]


def filter_referees(tournament, *, league_ids=(), experience="any", q="", only=None):
    """Active referees of the tournament that pass the filters, by name."""
    from soccer.models import Referee
    from soccer.models.referee import VERY_EXPERIENCED_LEVEL

    rows = (
        Referee.objects.filter(tournament=tournament, active=True)
        .select_related("person")
        .prefetch_related("league_eligibilities", "person__availability")
    )
    if only:
        rows = rows.filter(pk__in=list(only))
    rows = list(rows.order_by("person__last_name", "person__first_name", "pk"))
    league_ids = set(league_ids)
    out = []
    needle = (q or "").strip().casefold()
    for referee in rows:
        if league_ids and not (
            league_ids & {e.league_id for e in referee.league_eligibilities.all()}
        ):
            continue
        if experience == "experienced" and not referee.is_experienced:
            continue
        if (
            experience == "very"
            and (referee.experience_level or Decimal(0)) < VERY_EXPERIENCED_LEVEL
        ):
            continue
        if needle and needle not in referee.person.full_name.casefold():
            continue
        out.append(referee)
    return out


def referee_choices(tournament) -> list:
    """Choices for the referee pick list: the active referees grouped by league (a referee under
    every league they are eligible for), those eligible for none under "No league"."""
    from core.web.widgets import PickGroup, league_group
    from soccer.models import Referee

    rows = list(
        Referee.objects.filter(tournament=tournament, active=True)
        .select_related("person")
        .prefetch_related("league_eligibilities")
        .order_by("person__last_name", "person__first_name", "pk")
    )
    by_league: dict[int, list] = {}
    nowhere = []
    for referee in rows:
        ids = {e.league_id for e in referee.league_eligibilities.all()}
        for league_id in ids:
            by_league.setdefault(league_id, []).append(referee)
        if not ids:
            nowhere.append(referee)
    groups = [
        (league_group(league), [(r.pk, rname(r)) for r in by_league[league.pk]])
        for league in tournament.leagues.order_by("order", "abbrev")
        if league.pk in by_league
    ]
    if nowhere:
        groups.append((PickGroup("No league"), [(r.pk, rname(r)) for r in nowhere]))
    return groups


def rname(referee) -> str:
    return referee.person.full_name.strip()


def _tz(tournament):
    return zoneinfo.ZoneInfo(tournament.timezone)


def clip(row, day: datetime.date, tz) -> Window | None:
    """The part of an availability row on ``day``, in minutes, or ``None``."""
    start = datetime.datetime.combine(day, datetime.time(), tzinfo=tz)
    end = start + datetime.timedelta(days=1)
    a, b = max(row.starts_at.astimezone(tz), start), min(row.ends_at.astimezone(tz), end)
    if b <= a:
        return None
    return (int((a - start).total_seconds() // 60), int((b - start).total_seconds() // 60))


def merge(windows) -> list[Window]:
    from core.calendar.availability import merge as _merge

    return _merge(windows)


def day_windows(rows, day, tz) -> list[Window]:
    return merge(w for w in (clip(r, day, tz) for r in rows) if w)


def paint_day(windows, start: int, end: int, mode: str) -> list[Window]:
    """``windows`` after painting ``[start, end)`` available (join) or not available (cut)."""
    from core.calendar.availability import paint as _paint

    return _paint(windows, start=start, end=end, mode=mode)


def write_day(referee, day, new: list[Window], tz) -> None:
    """Make the referee's windows on ``day`` exactly ``new``. A row that touches the day is
    replaced by what it had outside the day plus ``new``."""
    from core.models import PersonAvailability

    start = datetime.datetime.combine(day, datetime.time(), tzinfo=tz)
    end = start + datetime.timedelta(days=1)
    touching = [r for r in referee.person.availability.all() if clip(r, day, tz)]
    unchanged = {(a, b) for a, b in day_windows(touching, day, tz)} == set(new)
    if unchanged and all(
        r.starts_at.astimezone(tz) >= start and r.ends_at.astimezone(tz) <= end for r in touching
    ):
        return
    for row in touching:
        before, after = row.starts_at.astimezone(tz), row.ends_at.astimezone(tz)
        row.delete()
        if before < start:
            PersonAvailability.objects.create(
                person=referee.person, starts_at=before, ends_at=start
            )
        if after > end:
            PersonAvailability.objects.create(person=referee.person, starts_at=end, ends_at=after)
    for s, e in new:
        PersonAvailability.objects.create(
            person=referee.person,
            starts_at=start + datetime.timedelta(minutes=s),
            ends_at=start + datetime.timedelta(minutes=e),
        )


def digest(referee) -> str:
    """A stable hash of the referee's windows, whatever order they come in."""
    parts = sorted(
        f"{r.starts_at.isoformat()}|{r.ends_at.isoformat()}"
        for r in referee.person.availability.all()
    )
    return hashlib.sha1("\n".join(parts).encode(), usedforsecurity=False).hexdigest()[:16]


def availability_blocks(referees, day, tz, *, on_shift=None) -> list[dict]:
    """One block wherever the available and on-shift referee sets stay constant:
    ``{"start", "end", "count", "names", "on_shift"}`` in minutes. ``on_shift``: a mapping
    referee id -> list of ``(start, end)`` minutes of the day (they still count)."""
    per = {r.pk: day_windows(r.person.availability.all(), day, tz) for r in referees}
    shift_edges = {
        max(0, min(DAY_MINUTES, m))
        for windows in (on_shift or {}).values()
        for window in windows
        for m in window
    }
    edges = sorted(
        {0, DAY_MINUTES} | {m for wins in per.values() for w in wins for m in w} | shift_edges
    )
    blocks: list[dict] = []
    for a, b in itertools.pairwise(edges):
        here = [r for r in referees if any(s <= a and b <= e for s, e in per[r.pk])]
        busy = [r for r in here if any(s < b and a < e for s, e in (on_shift or {}).get(r.pk, ()))]
        key = ([r.pk for r in here], [r.pk for r in busy])
        if blocks and blocks[-1]["_key"] == key and blocks[-1]["end"] == a:
            blocks[-1]["end"] = b
            continue
        blocks.append(
            {
                "_key": key,
                "start": a,
                "end": b,
                "count": len(here),
                "ids": [r.pk for r in here],
                "names": [rname(r) for r in here],
                "on_shift": sorted(rname(r) for r in busy),
            }
        )
    for block in blocks:
        block.pop("_key")
    return blocks


def assignments(tournament, referees):
    """``[(match, referee_id)]`` of the shifts of ``referees``."""
    from soccer.models import MatchReferee

    return list(
        MatchReferee.objects.filter(
            match__stage__league__tournament=tournament, referee__in=referees
        ).values_list("match_id", "referee_id")
    )


def _group(role: str) -> tuple[int, str, str]:
    """(order, key, header) of the column group of a person whose first role is ``role``."""
    from core.people import seats as people

    if role == people.REFEREE:
        return (0, "referee", "Referees")
    if role == people.JUDGE:
        return (1, "judge", "Judges")
    label = people.role_label(role)
    return (2, f"role:{role}", label if not role or label.endswith("s") else f"{label}s")


def build_data(
    tournament,
    staff,
    *,
    mode=MODE_PER,
    league_ids=(),
    experience="any",
    q="",
    only=None,
    may_paint=False,
    per_url="",
    base=None,
    shortfalls=None,
):
    """The calendar page's data (``base``, else built) with people as the columns, or, for
    ``count``, one pseudo column and a block per constant count of available referees.
    ``shortfalls``: the ``RoleShortfalls`` ``base`` was built with.

    Per person: the referees passing the filters (their hours painted as a location's), then
    everyone seated on a shown match, run or calendar item (unless the filters name referees);
    each item is a read-only card in the column of each person on it, and an item with an empty
    seat also in the "Missing people" column. ``per_url`` is the People page with the current
    filters: a count block links to it with ``&referee=`` for each referee it counts."""
    from core.calendar.page import Copies, band_events, build_calendar_data, column, event_cards
    from core.people import seats as people
    from core.people.role_shortfalls import RoleShortfalls

    shortfalls = shortfalls or RoleShortfalls(tournament, staff)
    data = base if base is not None else build_calendar_data(tournament, staff, shortfalls)
    tz = _tz(tournament)
    referees = filter_referees(
        tournament, league_ids=league_ids, experience=experience, q=q, only=only
    )
    days = [datetime.date.fromisoformat(d["date"]) for d in data["days"]]
    out = {**data, "unplaced": [], "by": "people", "mode": mode, "canAdd": False}
    if mode == MODE_COUNT:
        shifts_by_day: dict[str, dict[int, list[Window]]] = {}
        matches = {m["id"]: m for m in data["matches"] if m["kind"] == "match"}
        for match_id, rid in assignments(tournament, referees):
            m = matches.get(match_id)
            if m is not None:
                shifts_by_day.setdefault(m["day"], {}).setdefault(rid, []).append(
                    (m["start"], m["start"] + m["dur"])
                )
        out["tables"] = [column(-1, "Available", "count", "Referees")]
        out["matches"] = []
        events = []
        for day in days:
            for block in availability_blocks(
                referees, day, tz, on_shift=shifts_by_day.get(day.isoformat(), {})
            ):
                events.append(_block_event(day, block, len(events), per_url))
        out["events"] = events
        out["canPaint"] = False
        return out

    by_referee = {r.pk: r for r in referees}
    # (role, Person) of every shown item, by the item's key.
    seats: dict[str, list] = {}
    matches = [m for m in data["matches"] if m["kind"] == "match"]
    match_ids = {m["id"] for m in matches}
    from soccer.models import MatchReferee

    had_hours = set()  # (match, referee) whose hours covered the match when they were assigned
    for match_id, rid, first, last, covered in MatchReferee.objects.filter(
        match_id__in=match_ids
    ).values_list(
        "match_id",
        "referee_id",
        "referee__person__first_name",
        "referee__person__last_name",
        "hours_covered",
    ):
        if covered:
            had_hours.add((match_id, rid))
        seats.setdefault(f"match:{match_id}", []).append(
            (people.REFEREE, people.SeatPerson(f"referee:{rid}", f"{first} {last}".strip()))
        )
    runs = [m for m in data["matches"] if m["kind"] == "run"]
    for run_id, rows in people.run_people(tournament, [r["id"] for r in runs]).items():
        seats[f"run:{run_id}"] = rows
    for event_id, rows in people.event_people(
        tournament, [e["id"] for e in data["events"]]
    ).items():
        seats[f"event:{event_id}"] = rows

    columns: dict[str, dict] = {}
    for r in referees:
        columns[f"referee:{r.pk}"] = {
            **column(
                f"referee:{r.pk}",
                rname(r),
                "referee",
                "Referees",
                leagues=[e.league_id for e in r.league_eligibilities.all()],
                windows={
                    d.isoformat(): [
                        list(w) for w in day_windows(r.person.availability.all(), d, tz)
                    ]
                    for d in days
                },
                paint=r.pk if may_paint else None,
            ),
            "digest": digest(r),
            "roles": ["Referee"],
        }
    # A referee with an account is one person: their seats as that account (a run's judge, an
    # item's interviewer) go in the referee's column, so a double booking sits side by side.
    alias = {f"user:{r.person.user_id}": f"referee:{r.pk}" for r in referees if r.person.user_id}
    for key, rows in seats.items():
        seats[key] = [
            (role, people.SeatPerson(alias[p.key], p.name) if p.key in alias else p)
            for role, p in rows
        ]
    named = only is not None or bool(q)
    others: dict[str, tuple] = {}
    for rows in seats.values():
        for role, person in rows:
            if person.key in columns:
                label = people.role_label(role, people.RUN_NEEDS)
                if role != people.REFEREE and label not in columns[person.key]["roles"]:
                    columns[person.key]["roles"].append(label)
                continue
            if person.key.startswith("referee:"):
                continue
            if not named and person.key not in others:
                others[person.key] = (_group(role), person.name, [])
            if person.key in others:
                label = people.role_label(role, people.RUN_NEEDS)
                if label not in others[person.key][2]:
                    others[person.key][2].append(label)
    for key, (group, name, roles) in sorted(
        others.items(), key=lambda kv: (kv[1][0], kv[1][1].casefold())
    ):
        columns[key] = {**column(key, name, group[1], group[2]), "roles": roles}
    for key, text in shortfalls.by_seat.items():
        if key in columns:
            columns[key]["mark"] = text

    copies = Copies()
    missing = []

    def seat(item, key) -> bool:
        """Copy ``item`` into the columns of its people (and Missing); False if it is in none."""
        shown = False
        done = set()  # two seats of one person on one item: one copy
        for _role, person in seats.get(key, ()):
            if person.key in columns and person.key not in done:
                done.add(person.key)
                extra = {}
                if person.key.startswith("referee:") and item["kind"] == "match":
                    rid = int(person.key[8:])
                    extra["problem"] = _shift_problem(
                        by_referee[rid], item, tz, had_hours=(item["id"], rid) in had_hours
                    )
                copies.add(item, person.key, **extra)
                shown = True
        if not named and any(p["missing"] for p in item.get("people", ())):
            missing.append(item)
            shown = True
        return shown

    for item in data["matches"]:
        seat(item, f"{item['kind']}:{item['id']}")
    rest = []
    for event in data["events"]:
        # Its people filtered out (or none): the item still shows, as a band or in the lane.
        if not any([seat(card, f"event:{event['id']}") for card in event_cards(event)]):
            rest.append(event)
    if missing:
        columns[MISSING] = {
            **column(MISSING, "Missing people", MISSING, "Not staffed"),
            "roles": [],
        }
        for item in missing:
            copies.add(item, MISSING)
    out["tables"] = list(columns.values())
    out["matches"] = copies.items
    out["events"] = band_events(rest, out["tables"], lambda event: [])
    out["canPaint"] = bool(may_paint and referees)
    return out


def _shift_problem(referee, match, tz, *, had_hours=False) -> str:
    """The warning for a shift outside the referee's hours (what "Keep the shift" leaves behind),
    else an empty string. A referee with no hours at all is not judged, unless they had some for
    this match when they were assigned."""
    rows = [(row.starts_at, row.ends_at) for row in referee.person.availability.all()]
    if not rows and not had_hours:
        return ""
    day = datetime.date.fromisoformat(match["day"]) if isinstance(match["day"], str) else None
    if day is None:
        return ""
    start = datetime.datetime.combine(day, datetime.time(), tzinfo=tz)
    start += datetime.timedelta(minutes=match["start"])
    end = start.astimezone(datetime.UTC) + datetime.timedelta(minutes=match["dur"])
    from core.calendar.availability import covers

    if covers(rows, start, end):
        return ""
    from soccer.schedule import warnings

    return warnings.sentence(warnings.REFEREE_HOURS, referee=rname(referee))


def _block_event(day, block, index, per_url="") -> dict:
    """A count block as a calendar item holding the one column of its day. Hovering lists "15
    available · 2 on a shift: <names>"; clicking opens the Per referee view of those referees."""
    title = f"{block['count']} available"
    if block["on_shift"]:
        title += f" · {len(block['on_shift'])} on a shift: {', '.join(block['on_shift'])}"
    url = None
    if per_url and block["ids"]:
        url = per_url + "".join(f"&referee={pk}" for pk in block["ids"])
    return {
        "id": -(index + 1),
        "name": str(block["count"]),
        "kind": "count",
        "kindLabel": title,
        "categories": [],
        "colour": "",
        "scheduling": "",
        "venue": False,
        "info": False,
        "draft": False,
        "pub": "published",
        "public": False,
        "scope": {"kind": "competition", "disciplines": [], "leagues": [], "teams": []},
        "start": "",
        "end": "",
        "startLocal": "",
        "endLocal": "",
        "segments": [{"day": day.isoformat(), "start": block["start"], "end": block["end"]}],
        "held": [-1],
        "table": -1,
        "tables": [],
        "locations": [],  # on no location: the Field types filter keeps it
        "where": ", ".join(block["names"][:12]),
        "teamCount": 0,
        "conflicts": 0,
        "edit": False,
        "url": url,
    }
