"""The Runs page's schedule preview: proposed runs (from the generator or a CSV), checked on the
calendar before anything is saved.

``check`` runs the calendar's own run move check (``rescue.calendar_moves.evaluate_run_moves``) on
the proposed runs, so they clash with each other as well as with what is on the calendar. It only
reads, as the interview planner does with calendar items (``interviews.schedule``). The page draws
them dashed on the small calendar (``static/js/plan_preview.js``) and posts them back, perhaps
moved: ``parse`` reads them, ``check`` answers a drag, ``save`` writes them for good (refusing the
rows the check refuses).
"""

from __future__ import annotations

import datetime
import json
from contextlib import nullcontext
from dataclasses import dataclass, field

from auditlog.models import LogEntry
from django.db import transaction
from django.utils.translation import gettext
from django.utils.translation import gettext_lazy as _

from core.activity.audit import created_changes, import_context, log_bulk
from core.calendar.component import plan_item
from core.models import Field, Team, User, tournament_tz
from core.people import seats as people
from rescue.calendar_moves import (
    AVOID_PERIOD,
    LOCATION,
    RunMove,
    RunVerdict,
    evaluate_run_moves,
)
from rescue.models import MAP_STAGE_TYPES, RescueMap, RescueRound, RescueRun, RunPerson
from rescue.rules.service import time_limit, time_limits

UNREADABLE = _("The proposed runs could not be read. Generate again.")
#: What a CSV row names that the stage does not have, by the column.
_UNKNOWN = {
    "field": _("unknown field '%(name)s'"),
    "round": _("unknown round '%(name)s'"),
    "team": _("unknown team '%(name)s'"),
    "map": _("unknown map '%(name)s'"),
}
#: The run move check's kinds the calendar draws red: the field is taken or the time is avoided.
RED_KINDS = frozenset({LOCATION, AVOID_PERIOD})


class PlanError(Exception):
    """The posted runs cannot be checked or saved; the message says why."""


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
        """In UTC, as a saved run's: plain ``+`` on local time counts the hour a clock change
        skips."""
        return self.start.astimezone(datetime.UTC) + RescueRun(round=self.round).length_with(
            self.limit
        )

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
    team = run.team.name if run.team else gettext("No team")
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


class _Names:
    """The stage's rounds, teams, fields and maps by name (what the generator and a CSV name)."""

    def __init__(self, stage):
        tournament_id = stage.league.tournament_id
        self.rounds = {r.name: r for r in stage.rescue_rounds.all()}
        self.teams = {t.name: t for t in stage.league.teams.all()}
        self.fields = {
            f.name: f
            for f in Field.objects.filter(tournament_id=tournament_id, group=Field.Group.RESCUE)
        }
        self.maps = {m.name: m for m in stage.rescue_maps.all()}


def from_generated(stage, generated, judges_by_field: dict[str, User]) -> list[Planned]:
    """The generator's runs (``schedule_generator.GeneratedRun``), each field's run judged by
    ``judges_by_field[field name]`` when given."""
    names = _Names(stage)
    limit = time_limit(stage.pk)
    return [
        Planned(
            round=names.rounds[g.round_name],
            team=names.teams[g.team_name],
            field=names.fields[g.field_name],
            map=names.maps.get(g.map_name),
            start=g.start_time,
            group=str(g.normalization_group),
            judge=judges_by_field.get(g.field_name),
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
            _UNKNOWN[key] % {"name": row[key]}
            for key, found in (
                ("field", field_),
                ("round", round_ or not row["round"]),
                ("team", team or not row["team"]),
                ("map", map_ or not (row["map"] or needs_map)),
            )
            if not found
        ]
        if missing:
            errors.append(
                gettext("Row %(number)s: %(problems)s.")
                % {"number": number, "problems": ", ".join(missing)}
            )
            continue
        planned.append(Planned(round_, team, field_, map_, row["start"], row["group"], limit=limit))
    return planned, errors


def _create(stage, planned: list[Planned], actor=None) -> list[RescueRun]:
    if not planned:
        return []
    runs = [p.run(stage) for p in planned]
    RescueRun.assign_references(stage, runs)
    RescueRun.objects.bulk_create(runs)
    log_bulk(runs, action=LogEntry.Action.CREATE, actor=actor, changes_for=created_changes)
    seats = RunPerson.objects.bulk_create(
        RunPerson(run=run, user=p.judge, role=people.JUDGE)
        for run, p in zip(runs, planned, strict=True)
        if p.judge is not None
    )
    log_bulk(seats, action=LogEntry.Action.CREATE, actor=actor, changes_for=created_changes)
    return runs


def check(stage, planned: list[Planned]) -> None:
    """Run the calendar's check on every proposed run, with every other one on the calendar too;
    only reads. A proposed run has no number yet, so the check names it by its label."""
    moves = [
        RunMove(
            run=p.run(stage),
            # In UTC: Python compares two times of one zone by the clock on the wall.
            start=p.start.astimezone(datetime.UTC),
            end=p.end,
            location=p.field,
            judges={p.judge.pk: p.judge} if p.judge else {},
            resized=True,
            label=p.label,
        )
        for p in planned
    ]
    for p, verdict in zip(planned, evaluate_run_moves(stage.league, moves), strict=True):
        p.verdict = verdict


def save(stage, planned: list[Planned], *, actor, imported: bool) -> list[RescueRun]:
    """Write the proposed runs and their judges (the page showed the warnings; saving confirms
    them). Raises ``PlanError`` when the check refuses one; then nothing is written."""
    check(stage, planned)
    refused = [f"{p.label}: {line}" for p in planned for line in p.verdict.refused]
    if refused:
        raise PlanError(" ".join(refused))
    with import_context("rescue_csv") if imported else nullcontext(), transaction.atomic():
        return _create(stage, planned, actor)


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
    try:
        rows = json.loads(raw or "")
    except ValueError:
        raise PlanError(UNREADABLE) from None
    if not isinstance(rows, list) or not rows:
        raise PlanError(gettext("There is nothing to save. Generate or import first."))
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
