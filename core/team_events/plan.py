"""The server side of the Add events screen: turn the form's "When" choice into proposed
items (``core.team_events.planner`` does the placing), and report the warnings of items the user has
dragged. ``plan`` is what the screen shows; ``save_team_events`` writes what the user accepts.
"""

from __future__ import annotations

import datetime
import json
from dataclasses import dataclass

from core.audience import Audience, Directory
from core.calendar import hours as hours_module
from core.calendar.hours import DEFAULT_DAY_START
from core.ids import parse_pk, parse_pks
from core.models import Field, Team, tournament_tz
from core.team_events import planner as event_planner
from core.team_events.service import (
    RED_KINDS,
    _team_rows,
    event_spans,
    scope_team_ids,
    team_event_intervals,
)
from core.team_events.writes import probe_items, transition_of

FIRST_OPEN_HOUR = DEFAULT_DAY_START
MODES = ("once", "multiple", "per_team")


class PlanError(Exception):
    """The proposed items cannot be checked or saved; the message says why."""


def posted_rows(raw: str, *, unreadable: str, empty: str) -> list:
    """The proposed items a planner's page posts back as JSON; ``PlanError`` with ``unreadable``
    when it is no JSON and with ``empty`` when it is no list or holds nothing."""
    try:
        rows = json.loads(raw or "")
    except ValueError:
        raise PlanError(unreadable) from None
    if not isinstance(rows, list) or not rows:
        raise PlanError(empty)
    return rows


@dataclass
class Params:
    mode: str = "once"
    name: str = "Calendar item"
    length: int = 60
    instances: int = 2
    day: datetime.date | None = None
    start: datetime.time | None = None
    tables: tuple = ()
    disciplines: tuple = ()
    leagues: tuple = ()
    teams: tuple = ()
    audience: Audience | None = None
    exclude_event: int | None = None
    kind: str = "interview"
    scheduling: str = ""


def parse(tournament, body: dict) -> Params:
    """Read the screen's request; raises ``PlanError`` with words for the user."""
    mode = body.get("mode", "once")
    if mode not in MODES:
        raise PlanError("Choose Once, Multiple times or One slot per team.")

    def ints(name):
        return tuple(parse_pks(body.get(name, [])))

    try:
        length = 60 if body.get("length") in (None, "") else int(body["length"])
        instances = 2 if body.get("instances") in (None, "") else int(body["instances"])
    except (TypeError, ValueError) as exc:
        raise PlanError("Length and instances are whole numbers.") from exc
    if not 1 <= length <= 480:
        raise PlanError("A length is between 1 and 480 minutes.")
    if not 1 <= instances <= 60:
        raise PlanError("Instances are between 1 and 60.")
    day = start = None
    if body.get("day"):
        try:
            day = datetime.date.fromisoformat(str(body["day"]))
        except ValueError as exc:
            raise PlanError("Send the day as 2027-04-09.") from exc
    if body.get("start"):
        try:
            start = datetime.time.fromisoformat(str(body["start"]))
        except ValueError as exc:
            raise PlanError("Send the start as 09:30.") from exc
    audience = None
    if "audience" in body:
        raw = body.get("audience")
        audience = Audience.from_values(
            [v for v in raw if isinstance(v, str)] if isinstance(raw, list) else [],
            Directory(tournament),
        )
    return Params(
        mode=mode,
        name=(body.get("name") or "Calendar item").strip()[:100] or "Calendar item",
        length=length,
        instances=instances,
        day=day,
        start=start,
        tables=ints("tables"),
        disciplines=tuple(d for d in body.get("disciplines", []) if isinstance(d, str)),
        leagues=ints("leagues"),
        teams=ints("teams"),
        audience=audience,
        exclude_event=parse_pk(body.get("exclude_event")),
        kind=str(body.get("kind") or "interview")[:40],
        scheduling=body.get("scheduling")
        if body.get("scheduling") in ("info", "try", "avoid")
        else "",
    )


def scope_teams(tournament, params: Params) -> list[Team]:
    rows = _team_rows([tournament.pk])
    if params.audience is not None:
        ids = params.audience.team_ids(rows)
    else:
        ids = scope_team_ids(
            rows,
            disciplines=params.disciplines,
            league_ids=params.leagues,
            team_ids=params.teams,
            tournament_id=tournament.pk,
        )
    return list(
        Team.objects.filter(pk__in=ids)
        .select_related("league")
        .order_by("league__order", "league__abbrev", "name", "pk")
    )


def busy_spans(tournament, team_ids, table_ids):
    """Spans that keep teams and tables busy: games, Rescue runs and events."""
    from core.calendar.busy import holds

    teams = {t: [] for t in team_ids}
    tables = {t: [] for t in table_ids}
    # Matches and runs of the teams or on the tables (core.calendar.busy, the check every
    # write shares).
    for hold in holds(tournament, location_ids=table_ids, team_ids=team_ids):
        span = (hold.start, hold.end)
        if hold.location_id in tables:
            tables[hold.location_id].append(span)
        for team_id in hold.team_ids & teams.keys():
            teams[team_id].append(span)
    for team_id, spans in team_event_intervals(tournament, team_ids).items():
        teams.setdefault(team_id, []).extend(spans)
    held = event_spans(tournament, "field")
    for table_id, spans in tables.items():
        spans.extend((s, e) for s, e, _ in held.get(table_id, ()))
    return teams, tables


def place(tournament, params: Params) -> list[dict]:
    """The proposed items of the "When" choice, each ``{start, end, tables, team, name}``
    with aware datetimes (``team`` a ``Team`` or ``None``; ``tables`` ``Field`` rows)."""
    tz = tournament_tz(tournament)
    days = hours_module.tournament_days(tournament)
    length = datetime.timedelta(minutes=params.length)
    tables = list(Field.objects.filter(tournament=tournament, pk__in=params.tables))
    if len(tables) != len(set(params.tables)):
        raise PlanError("Choose fields of this tournament.")
    day = params.day if params.day in days else days[0]
    # With no start given, an item starts when the chosen tables open that day (their hours),
    # else at 09:00.
    opens = params.start or hours_module.first_open(tournament, tables, day) or FIRST_OPEN_HOUR
    first_open = datetime.datetime.combine(day, opens, tzinfo=tz)
    if params.mode == "once":
        slots = event_planner.place_once(
            first_open, length, drag_start=first_open if params.start else None
        )
        return [
            {
                "start": s.start,
                "end": s.end,
                "tables": tables,
                "team": None,
                "name": params.name,
            }
            for s in slots
        ]
    if params.mode == "multiple":
        slots = event_planner.place_instances(
            days, params.instances, length, start_time=opens, tz=tz
        )
        total = len(slots)
        return [
            {
                "start": s.start,
                "end": s.end,
                "tables": tables,
                "team": None,
                "name": f"{params.name} {s.index + 1}/{total}",
            }
            for s in slots
        ]
    teams = scope_teams(tournament, params)
    team_busy, table_busy = busy_spans(tournament, [t.pk for t in teams], [t.pk for t in tables])
    resources = [t.pk for t in tables] or [None]
    slots = event_planner.place_per_team(
        [t.pk for t in teams],
        length,
        start=first_open,
        resources=resources,
        busy_by_team=team_busy,
        occupied={r: table_busy.get(r, []) for r in resources if r is not None},
        transition=transition_of(tournament),
    )
    by_id = {t.pk: t for t in teams}
    by_table = {t.pk: t for t in tables}
    return [
        {
            "start": s.start,
            "end": s.end,
            "tables": [by_table[s.resource]] if s.resource in by_table else [],
            "team": by_id[s.team],
            "name": f"{params.name}: {by_id[s.team].name}"[:120],
        }
        for s in slots
    ]


def items_from_json(tournament, raw: list) -> list[dict]:
    """The items the screen holds after dragging, back from JSON (local ISO times)."""
    tz = tournament_tz(tournament)
    out = []
    table_ids = {pk for item in raw for pk in parse_pks(item.get("tables", []))}
    tables = {f.pk: f for f in Field.objects.filter(tournament=tournament, pk__in=table_ids)}
    team_ids = set(parse_pks(item.get("team") for item in raw))
    teams = {
        t.pk: t
        for t in Team.objects.filter(league__tournament=tournament, pk__in=team_ids).select_related(
            "league"
        )
    }
    for item in raw:
        try:
            start = datetime.datetime.fromisoformat(str(item["start"])).replace(tzinfo=tz)
            end = datetime.datetime.fromisoformat(str(item["end"])).replace(tzinfo=tz)
        except (KeyError, ValueError) as exc:
            raise PlanError("An item has no valid start and end.") from exc
        if end <= start:
            raise PlanError("An item must end after it starts.")
        wanted = parse_pks(item.get("tables", []))
        if any(t not in tables for t in wanted):
            raise PlanError("Choose fields of this tournament.")
        team = parse_pk(item.get("team"))
        if item.get("team") and team not in teams:
            raise PlanError("A team of another tournament cannot be added.")
        out.append(
            {
                "start": start,
                "end": end,
                "tables": [tables[t] for t in wanted],
                "team": teams[team] if team else None,
                "name": (item.get("name") or "").strip(),
            }
        )
    return out


def form_scope(params: Params, tournament) -> dict:
    """The shared part of the batch (the scope lists as the service wants them)."""
    from core.models import League

    if params.audience is not None:
        return {
            "audience": params.audience,
            "kind": params.kind,
            **({"scheduling": params.scheduling} if params.scheduling else {}),
        }
    return {
        "disciplines": list(params.disciplines),
        "leagues": list(League.objects.filter(tournament=tournament, pk__in=params.leagues)),
        "teams": list(Team.objects.filter(league__tournament=tournament, pk__in=params.teams)),
        "kind": params.kind,
        **({"scheduling": params.scheduling} if params.scheduling else {}),
    }


def marks(tournament, items: list[dict], scope: dict, exclude_pk=None) -> list[dict]:
    """Per item: its warnings, ``level`` red or amber (``ok`` when none). ``exclude_pk`` is an
    event being edited: its saved time does not clash with itself."""
    found = probe_items(tournament, {"name": "x", **scope}, items, exclude_pk=exclude_pk)
    out = []
    for i in range(len(items)):
        warnings = found.get(i, [])
        level = (
            "red" if any(w.kind in RED_KINDS for w in warnings) else "amber" if warnings else "ok"
        )
        out.append({"level": level, "reasons": [w.text for w in warnings]})
    return out


def as_json(tournament, items: list[dict], mark_rows: list[dict]) -> list[dict]:
    """Items for the browser: local ISO times plus day and minutes for the calendar layer."""
    tz = tournament_tz(tournament)
    out = []
    for item, mark in zip(items, mark_rows, strict=True):
        s, e = item["start"].astimezone(tz), item["end"].astimezone(tz)
        out.append(
            {
                "name": item["name"],
                "start": s.strftime("%Y-%m-%dT%H:%M"),
                "end": e.strftime("%Y-%m-%dT%H:%M"),
                "day": s.date().isoformat(),
                "s": s.hour * 60 + s.minute,
                "e": min(1440, (e.hour * 60 + e.minute) if e.date() == s.date() else 1440),
                "tables": [t.pk for t in item["tables"]],
                "team": item["team"].pk if item["team"] else None,
                **mark,
            }
        )
    return out
