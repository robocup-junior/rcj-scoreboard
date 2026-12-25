"""The Runs page's schedule preview: proposed runs (from the generator or a CSV), checked on the
calendar before anything is saved.

``check`` writes the proposed runs and their judge seats inside a savepoint, runs the calendar's
own run move check (``rescue.calendar_moves.evaluate_run_move``) on each, so they clash with each
other as well as with what is on the calendar, and rolls back, as the interview planner does with
calendar items (``interviews.schedule``). The page draws them dashed on the small calendar
(``static/js/plan_preview.js``) and posts them back, perhaps moved: ``parse`` reads them, ``check``
answers a drag, ``save`` writes them for good (refusing the rows the check refuses).
"""

from __future__ import annotations

import datetime
import re
from contextlib import nullcontext
from dataclasses import dataclass, field

from django.db import transaction

from core.activity.audit import import_context, log_created
from core.calendar.component import plan_item
from core.calendar.hours import TournamentHours, tournament_span
from core.models import Field, Team, User, tournament_tz
from core.people import service as people
from core.team_events.models import AVOID
from core.team_events.plan import PlanError, busy_spans, posted_rows
from core.team_events.planner import align_up
from core.team_events.service import labelled_events
from rescue.calendar_moves import AVOID_PERIOD, LOCATION, RunVerdict, evaluate_run_move
from rescue.models import MAP_STAGE_TYPES, RescueMap, RescueRound, RescueRun, RunPerson
from rescue.rules.service import time_limit, time_limits
from rescue.schedule_generator import GeneratedRun

UNREADABLE = "The proposed runs could not be read. Generate again."
#: The run move check's kinds the calendar draws red: the field is taken or the time is avoided.
RED_KINDS = frozenset({LOCATION, AVOID_PERIOD})


@dataclass
class Planned:
    """One proposed run as the page shows it. ``verdict``: the run move check of it."""

    round: RescueRound | None
    team: Team | None
    field: Field
    map: RescueMap | None
    start: datetime.datetime
    group: str = ""
    judge: User | None = None
    verdict: RunVerdict = field(default_factory=RunVerdict)
    #: The stage's time limit (``time_limits``): a planned run with no round ends as the saved one.
    limit: int | None = None

    def run(self, stage) -> RescueRun:
        return RescueRun(
            stage=stage,
            round=self.round,
            team=self.team,
            field=self.field,
            map=self.map,
            start_time=self.start,
            normalization_group=self.group,
        )

    @property
    def end(self) -> datetime.datetime:
        return self.start + RescueRun(round=self.round).length_with(self.limit)

    @property
    def label(self) -> str:
        return label_of(self)

    @property
    def level(self) -> str:
        if self.verdict.refused or self.verdict.kinds & RED_KINDS:
            return "red"
        return "amber" if self.verdict.lines else "ok"

    @property
    def reasons(self) -> list[str]:
        return [*self.verdict.refused, *self.verdict.lines]


def judges_of(tournament) -> dict[int, str]:
    """``{user id: name}`` of the people holding the Rescue judge role (accounts only: a run's
    judge seat is an account)."""
    found = {}
    for person in people.candidates(tournament, people.JUDGE):
        key = people.split_key(person.key)
        if key and key[0] == "user":
            found[key[1]] = person.name
    return found


def label_of(run) -> str:
    """What the calendar card calls a run (saved or proposed): "R2 · Line Followers"."""
    team = run.team.name if run.team else "No team"
    return f"{run.round.name} · {team}" if run.round else team


def double_booked(tournament) -> set[int]:
    """The scheduled runs of ``tournament`` whose judge is on another run at the same time."""
    spans: dict[int, list] = {}
    seats = list(
        RunPerson.objects.filter(
            role=people.JUDGE,
            run__stage__league__tournament=tournament,
            run__start_time__isnull=False,
        ).select_related("run__round", "run__map")
    )
    limits = time_limits({seat.run.stage_id for seat in seats})
    for seat in seats:
        run = seat.run
        spans.setdefault(seat.user_id, []).append(
            (run.start_time, run.start_time + run.length_with(limits[run.stage_id]), run.pk)
        )
    busy = set()
    for rows in spans.values():
        rows.sort()
        latest = None  # the run reaching furthest so far: whatever starts before its end overlaps
        for start, end, pk in rows:
            if latest is not None and start < latest[0]:
                busy |= {pk, latest[1]}
            if latest is None or end > latest[0]:
                latest = (end, pk)
    return busy


def calendar_fit(stage, teams, fields):
    """``fit(start, length, pairs)`` for ``stage``: the earliest start at or after ``start``
    where every ``(team, field)`` of ``pairs`` is free for ``length``: the field open
    (a field with no hours on any day is not limited), no Avoid item, no busy span."""
    league = stage.league
    tournament = league.tournament
    tz = tournament_tz(tournament)
    end_of_days = tournament_span(tournament)[1]
    team_busy, field_busy = busy_spans(tournament, [t.pk for t in teams], [f.pk for f in fields])
    avoid = [
        (event.starts_at, event.ends_at)
        for event, league_id in labelled_events(tournament, AVOID)
        if league_id in (None, league.pk)
    ]
    hours = TournamentHours(tournament, list(fields))
    # field id -> its open spans; absent: not limited
    open_by_field = {f.pk: hours.spans(f, league) for f in hours.fields if hours.limits(f)}

    def blocked_until(start, end, pairs):
        """The later start the first blocker forces, or ``None`` when the slot fits."""
        for span_start, span_end in avoid:
            if span_start < end and start < span_end:
                return span_end
        for team, field_ in pairs:
            for span_start, span_end in team_busy.get(team.pk, []) + field_busy.get(field_.pk, []):
                if span_start < end and start < span_end:
                    return span_end
            if field_.pk in open_by_field:
                windows = open_by_field[field_.pk]
                if not any(ws <= start and end <= we for ws, we in windows):
                    return min((ws for ws, _ in windows if ws > start), default=end_of_days)
        return None

    def fit(start, length, pairs):
        candidate = start  # a free slot keeps its time: a round's runs stay back to back
        while candidate < end_of_days:
            later = blocked_until(candidate, candidate + length, pairs)
            if later is None:
                return candidate
            candidate = align_up(later, 5)  # pushed past a blocker: its end, on 5 minutes
        raise ValueError(
            "The runs do not fit before the end of the tournament: "
            f"no free time for {len(pairs)} run(s) of {int(length.total_seconds() // 60)} minutes "
            f"from {start.astimezone(tz):%a %-d %b %H:%M %Z}."
        )

    return fit


class _Names:
    """The stage's rounds, teams, fields and maps by name (what a CSV names)."""

    def __init__(self, stage):
        tournament_id = stage.league.tournament_id
        self.rounds = {r.name: r for r in stage.rescue_rounds.all()}
        self.teams = {t.name: t for t in stage.league.teams.all()}
        self.fields = {
            f.name: f
            for f in Field.objects.filter(tournament_id=tournament_id, group=Field.Group.RESCUE)
        }
        self.maps = {m.name: m for m in stage.rescue_maps.all()}


def from_generated(
    stage, generated: list[GeneratedRun], judges: dict[Field, User]
) -> list[Planned]:
    """The generator's runs, each judged by the one of ``judges`` its field has, if any."""
    limit = time_limit(stage.pk)
    return [
        Planned(
            round=g.round,
            team=g.team,
            field=g.field,
            map=g.map,
            start=g.start,
            group=str(g.group),
            judge=judges.get(g.field),
            limit=limit,
        )
        for g in generated
    ]


def from_rows(stage, rows: list[tuple[int, dict]]) -> tuple[list[Planned], list[str]]:
    """CSV rows as ``(row number, {round, team, map, field, start (aware), group})`` pairs, as
    proposed runs, and one error per row naming what is unknown."""
    names = _Names(stage)
    needs_map = stage.stage_type in MAP_STAGE_TYPES
    planned, errors = [], []
    limit = time_limit(stage.pk)
    for number, row in rows:
        field_ = names.fields.get(row["field"])
        round_ = names.rounds.get(row["round"]) if row["round"] else None
        team = names.teams.get(row["team"]) if row["team"] else None
        map_ = names.maps.get(row["map"]) if row["map"] else None
        missing = [
            f"unknown {what} '{row[key]}'"
            for what, key, found in (
                ("field", "field", field_),
                ("round", "round", round_ or not row["round"]),
                ("team", "team", team or not row["team"]),
                ("map", "map", map_ or not (row["map"] or needs_map)),
            )
            if not found
        ]
        if missing:
            errors.append(f"Row {number}: {', '.join(missing)}.")
            continue
        planned.append(Planned(round_, team, field_, map_, row["start"], row["group"], limit=limit))
    return planned, errors


def _create(stage, planned: list[Planned], actor=None) -> list[RescueRun]:
    if not planned:
        return []
    runs = [p.run(stage) for p in planned]
    RescueRun.assign_references(stage, runs)
    RescueRun.objects.bulk_create(runs)
    log_created(runs, actor=actor)
    seats = RunPerson.objects.bulk_create(
        RunPerson(run=run, user=p.judge, role=people.JUDGE)
        for run, p in zip(runs, planned, strict=True)
        if p.judge is not None
    )
    log_created(seats, actor=actor)
    return runs


_RUN_REF = re.compile(r"\brun (\d+) · \S+(?: \([^)]*\))?")


def _mark(planned: list[Planned], runs: list[RescueRun]) -> None:
    """Each proposed run's check, with every other one on the calendar too. The check names a
    run by its number; a proposed run has none worth showing, so it is named by its label."""
    labels = {run.number: p.label for run, p in zip(runs, planned, strict=True)}

    def named(text):
        return _RUN_REF.sub(lambda m: labels.get(int(m[1]), m[0]), text)

    for run, p in zip(runs, planned, strict=True):
        verdict = evaluate_run_move(run, run.start_time, run.field, resized=True)
        verdict.refused = [named(t) for t in verdict.refused]
        verdict.soft = list(dict.fromkeys(named(t) for t in verdict.soft))
        p.verdict = verdict


def check(stage, planned: list[Planned]) -> None:
    """Run the calendar's check on every proposed run; writes nothing."""
    with transaction.atomic():
        _mark(planned, _create(stage, planned))
        transaction.set_rollback(True)


def save(stage, planned: list[Planned], *, actor, imported: bool) -> list[RescueRun]:
    """Write the proposed runs and their judges (the page showed the warnings; saving confirms
    them). Raises ``PlanError`` when the check refuses one; then nothing is written."""
    with import_context("rescue_csv") if imported else nullcontext(), transaction.atomic():
        runs = _create(stage, planned, actor)
        _mark(planned, runs)
        refused = [f"{p.label}: {line}" for p in planned for line in p.verdict.refused]
        if refused:
            raise PlanError(" ".join(refused))
    return runs


def to_json(tournament, planned: list[Planned]) -> list[dict]:
    """The proposed runs for the page, in local time: what ``parse`` reads back (``round``,
    ``team``, ``table``, ``map``, ``group``, ``judge``, ``start``) plus the card's label, the
    check's ``level`` and ``reasons``, and the time and field in words."""
    return [
        {
            **plan_item(tournament, p.start, p.end, p.field, p.label, p.level, p.reasons),
            "round": p.round.pk if p.round else None,
            "team": p.team.pk if p.team else None,
            "map": p.map.pk if p.map else None,
            "group": p.group,
            "judge": str(p.judge.pk) if p.judge else "",
        }
        for p in planned
    ]


def parse(stage, raw: str) -> list[Planned]:
    """The posted runs (``to_json``), checked: rounds and maps of ``stage``, teams of its league,
    rescue fields of its tournament, judges holding the Rescue judge role."""
    rows = posted_rows(
        raw, unreadable=UNREADABLE, empty="There is nothing to save. Generate or import first."
    )
    tournament = stage.league.tournament
    rounds = stage.rescue_rounds.in_bulk()
    teams = stage.league.teams.in_bulk()
    fields = Field.objects.filter(tournament=tournament, group=Field.Group.RESCUE).in_bulk()
    maps = stage.rescue_maps.in_bulk()
    judges = User.objects.filter(pk__in=judges_of(tournament)).in_bulk()
    tz = tournament_tz(tournament)
    needs_map = stage.stage_type in MAP_STAGE_TYPES

    def pick(table, value):
        if value in (None, ""):
            return None
        return table[int(value)]

    planned = []
    limit = time_limit(stage.pk)
    for row in rows:
        try:
            item = Planned(
                round=pick(rounds, row["round"]),
                team=pick(teams, row["team"]),
                field=fields[int(row["table"])],
                map=pick(maps, row["map"]),
                start=datetime.datetime.fromisoformat(row["start"]).replace(tzinfo=tz),
                group=str(row.get("group") or "")[:80],
                judge=pick(judges, row.get("judge")),
                limit=limit,
            )
        except KeyError, TypeError, ValueError:
            raise PlanError(UNREADABLE) from None
        if needs_map != (item.map is not None):
            raise PlanError(UNREADABLE)
        planned.append(item)
    return planned
