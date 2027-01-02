"""Rescue to-dos about runs that need a decision: who judges, on which map, when, by which rules,
and what the public sees.

``rescue.todo`` adds :func:`items` to each Rescue league. Every kind is one line per league,
however many runs it is about; its ``covers`` name each problem, so a dismissed line comes back
with a new one. A tournament can switch each kind off and change its time
(``core.setup.todo_rules``).
"""

from __future__ import annotations

import hashlib
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from urllib.parse import urlencode

from django.db.models import Prefetch
from django.urls import reverse

from core.models import League, Stage, Team
from core.people.seats import JUDGE
from core.people.service import held_permissions
from core.roles import Cap
from core.scopes import staff_snapshots_for
from core.setup.todo import PHASE_STAGES, TodoContext, TodoItem
from core.setup.todo_rules import RESCUE, TodoKind
from rescue.calendar_moves import JUDGE as JUDGE_BUSY
from rescue.calendar_moves import (
    LOCATION,
    OUTSIDE_DATES,
    OUTSIDE_HOURS,
    TEAM,
    RunMove,
    evaluate_run_moves,
)
from rescue.models import (
    MAP_STAGE_TYPES,
    RUN_STAGE_TYPES,
    RescueMap,
    RescuePublishedRound,
    RescueRun,
    RunPerson,
)
from rescue.rules.rescore import OldRules, old_rules
from rescue.rules.service import time_limits

NO_JUDGE = "rescue_no_judge"
JUDGE_ROLE = "rescue_judge_role"
MAP_NOT_READY = "rescue_map_not_ready"
DRAFT_STAGE = "rescue_draft_stage"
CLASH = "rescue_clash"
MISSING_RUNS = "rescue_missing_runs"
OLD_RULES = "rescue_old_rules"
UNPUBLISHED = "rescue_unpublished_round"

KINDS = (
    TodoKind(NO_JUDGE, "A Rescue run has no judge", RESCUE, before=240, lowest=15, highest=2880, due="the run", urgent=True),
    TodoKind(JUDGE_ROLE, "The judge of a Rescue run no longer has the judge role", RESCUE, due="the run", urgent=True),
    TodoKind(MAP_NOT_READY, "The map of a Rescue run is not marked ready", RESCUE, before=240, lowest=15, highest=2880, due="the run", urgent=True),
    TodoKind(DRAFT_STAGE, "Rescue runs start, but their stage is still a draft", RESCUE, before=1440, lowest=60, highest=20160, due="the first run"),
    TodoKind(CLASH, "Two Rescue runs clash, or a run lies outside the hours", RESCUE, due="the run"),
    TodoKind(MISSING_RUNS, "Rescue runs without a time, or teams without a run in a round", RESCUE, before=2880, lowest=60, highest=43200, due="the first day"),
    TodoKind(OLD_RULES, "Rescue runs were scored with older rules", RESCUE, help="As soon as the rules change."),
    TodoKind(UNPUBLISHED, "A Rescue round is scored, but not public", RESCUE, help="When every run of the round has a score."),
)  # fmt: skip

#: What of a run's move check is a problem of the schedule. A period to avoid and a test field are
#: choices somebody made.
PROBLEMS = frozenset({LOCATION, TEAM, JUDGE_BUSY, OUTSIDE_DATES, OUTSIDE_HOURS})
#: So many names or problems stand in a line.
SHOWN = 3


@dataclass
class RunData:
    runs: dict[int, list[RescueRun]] = field(default_factory=dict)  # by stage, by start
    ready_maps: set[int] = field(default_factory=set)
    #: The judges of runs still to come who may not enter a result any more: ``{user id: name}``.
    lost_judges: dict[int, str] = field(default_factory=dict)
    teams: dict[int, dict[int, str]] = field(default_factory=dict)  # by league: ``{id: name}``
    limits: dict[int, int | None] = field(default_factory=dict)  # time limits by stage
    published: set[tuple[int, int]] = field(default_factory=set)  # (stage id, round id)
    old_rules: dict[int, OldRules] = field(default_factory=dict)  # by stage


def _run_stages(league: League, ctx: TodoContext) -> list[Stage]:
    return [
        stage
        for stage in ctx.stages_by_league.get(league.pk, [])
        if stage.league_app == "rescue" and stage.stage_type in RUN_STAGE_TYPES
    ]


def load(ctx: TodoContext, leagues: Iterable[League]) -> RunData:
    stages = {stage.pk: stage for league in leagues for stage in _run_stages(league, ctx)}
    if not stages or ctx.tournament.is_archived:
        return RunData()
    runs = defaultdict(list)
    for run in (
        RescueRun.objects.filter(stage_id__in=stages)
        .select_related("round", "team", "field")
        .prefetch_related(Prefetch("people", RunPerson.objects.select_related("user")))
        .defer("judge_log", "comment")
        .order_by("start_time", "pk")
    ):
        run.stage = stages[run.stage_id]
        runs[run.stage_id].append(run)
    if not runs:
        return RunData()
    data = RunData(
        runs=dict(runs),
        ready_maps=set(
            RescueMap.objects.filter(stage_id__in=runs, is_finished=True).values_list(
                "pk", flat=True
            )
        ),
        limits=time_limits(runs),
        published=set(
            RescuePublishedRound.objects.filter(stage_id__in=runs).values_list(
                "stage_id", "round_id"
            )
        ),
        old_rules=old_rules(runs),
    )
    data.lost_judges = _lost_judges(ctx, runs)
    if any(ctx.rules.on(MISSING_RUNS, league) for league in leagues):
        rows = Team.objects.filter(league__in=leagues).order_by("name")
        for league_id, pk, name in rows.values_list("league_id", "pk", "name"):
            data.teams.setdefault(league_id, {})[pk] = name
    return data


def _judges(run) -> list[RunPerson]:
    return [seat for seat in run.people.all() if seat.role == JUDGE]


def _lost_judges(ctx, runs) -> dict[int, str]:
    seated = {
        seat.user_id: seat.user
        for rows in runs.values()
        for run in rows
        if _waits_for_judge(run)
        for seat in _judges(run)
    }
    if not seated:
        return {}
    holders = set(
        held_permissions(
            person__tournament=ctx.tournament,
            person__user_id__in=seated,
            role__permission=JUDGE,
        ).values_list("person__user_id", flat=True)
    )
    lost = {pk: user for pk, user in seated.items() if pk not in holders}
    if not lost:
        return {}
    staff = staff_snapshots_for(lost.values(), ctx.tournament, with_reviews=False)
    return {
        pk: user.get_full_name() or user.email
        for pk, user in lost.items()
        # Whoever enters results judges any run, with or without the role.
        if Cap.RESULTS_ENTER not in staff[pk].caps(sport="rescue")
    }


def _waits_for_judge(run) -> bool:
    return run.status == RescueRun.Status.PENDING and run.start_time is not None


def _to_come(run, now) -> bool:
    return _waits_for_judge(run) and run.start_time >= now


def items(league: League, ctx: TodoContext, data: RunData) -> list[TodoItem]:
    stages = [stage for stage in _run_stages(league, ctx) if data.runs.get(stage.pk)]
    if not stages:
        return []
    make = _Lines(league, ctx, data, stages)
    built = (
        (NO_JUDGE, make.no_judge),
        (JUDGE_ROLE, make.judge_role),
        (MAP_NOT_READY, make.map_not_ready),
        (DRAFT_STAGE, make.draft_stage),
        (CLASH, make.clash),
        (MISSING_RUNS, make.missing_runs),
        (OLD_RULES, make.old_rules),
        (UNPUBLISHED, make.unpublished),
    )
    # The list leaves out what is off anyway; this saves working it out.
    found = (build() for step, build in built if ctx.rules.on(step, league))
    return [item for item in found if item is not None]


class _Lines:
    """The lines of one league. A method returns its item, or None when nothing is wrong."""

    def __init__(self, league, ctx, data, stages):
        self.league, self.ctx, self.data, self.stages = league, ctx, data, stages
        self.runs = [run for stage in stages for run in data.runs[stage.pk]]
        self.to_come = sorted(
            (run for run in self.runs if _to_come(run, ctx.now)), key=lambda run: run.start_time
        )

    def _soon(self, step) -> list[RescueRun]:
        """The runs that start within the step's time."""
        until = self.ctx.now + self.ctx.rules.before(step, self.league)
        return [run for run in self.to_come if run.start_time <= until]

    def _item(self, step, problems, *, title, hint, url, cap, stage=None, due=None, required=True):
        """``problems``: what tells one problem from another, for ``covers``."""
        base = f"league:{self.league.pk}:{step}"
        return self.ctx.item(
            key=base,
            covers=tuple(dict.fromkeys(f"{base}:{problem}" for problem in problems)),
            league=self.league,
            stage=stage,
            phase=PHASE_STAGES,
            step=step,
            title=title,
            hint=hint,
            url=url,
            cap=cap,
            required=required,
            during_event=True,
            due=due,
            done=False,
        )

    def _url(self, name, stage, **query) -> str:
        url = reverse(
            f"rescue:{name}",
            kwargs={
                "slug": self.ctx.tournament.slug,
                "abbrev": self.league.abbrev,
                "pk": stage.pk,
            },
        )
        return f"{url}?{urlencode(query)}" if query else url

    def _runs_page(self, stage, **query) -> str:
        """The list on the stage's Runs page. ``once``: the link leaves the filter somebody saved
        there alone."""
        return self._url("stage_runs", stage, **query, once=1) + "#runs"

    def _run_page(self, run) -> str:
        return reverse(
            "rescue:stage_run",
            kwargs={
                "slug": self.ctx.tournament.slug,
                "abbrev": self.league.abbrev,
                "pk": run.stage_id,
                "run_pk": run.pk,
            },
        )

    def _at(self, moment) -> str:
        local = moment.astimezone(self.ctx.tz)
        day = (
            ""
            if local.date() == self.ctx.now.astimezone(self.ctx.tz).date()
            else f"{local:%a %-d %b} "
        )
        return f"{day}{local:%H:%M %Z}"

    def _named(self, runs) -> str:
        """ "12 · RL#1:05 at 10:00 CET (Alpha)" for the first few runs."""
        return _some(
            f"{run.reference} at {self._at(run.start_time)}"
            + (f" ({run.team.name})" if run.team_id else "")
            for run in runs
        )

    def no_judge(self):
        runs = [run for run in self._soon(NO_JUDGE) if not _judges(run)]
        if not runs:
            return None
        one = len(runs) == 1
        return self._item(
            NO_JUDGE,
            [run.pk for run in runs],
            title=(
                f"Run {runs[0].reference} has no judge"
                if one
                else f"{len(runs)} runs of {self.league.abbrev} have no judge"
            ),
            hint=f"{self._named(runs)}.",
            url=self._run_page(runs[0]) if one else self._runs_page(runs[0].stage, judge="none"),
            cap=Cap.SCHEDULE_EDIT,
            due=runs[0].start_time,
        )

    def judge_role(self):
        lost = self.data.lost_judges
        # Also a run that should have started: its judge stands there and cannot begin.
        waiting = sorted(filter(_waits_for_judge, self.runs), key=lambda run: run.start_time)
        pairs = [
            (run, seat.user_id) for run in waiting for seat in _judges(run) if seat.user_id in lost
        ]
        if not pairs:
            return None
        names = list(dict.fromkeys(lost[user_id] for _run, user_id in pairs))
        count = len({run.pk for run, _user_id in pairs})
        return self._item(
            JUDGE_ROLE,
            [f"{run.pk}:{user_id}" for run, user_id in pairs],
            title=f"{_some(names)} cannot enter the result of {_count(count, 'run')} any more",
            hint=(
                f"The Rescue judge role is gone. Next: {self._named([pairs[0][0]])}. "
                "Give the role back, or pick another judge."
            ),
            url=self._run_page(pairs[0][0]),
            cap=Cap.SCHEDULE_EDIT,
            due=pairs[0][0].start_time,
        )

    def map_not_ready(self):
        maps, first = {}, None
        for run in self._soon(MAP_NOT_READY):
            if run.stage.stage_type not in MAP_STAGE_TYPES or run.map_id is None:
                continue
            if run.map_id not in self.data.ready_maps:
                first = first or run
                maps.setdefault(run.map_id, []).append(run)
        if not maps:
            return None
        names = dict(RescueMap.objects.filter(pk__in=maps).values_list("pk", "name"))
        count = sum(map(len, maps.values()))
        return self._item(
            MAP_NOT_READY,
            maps,
            title=(
                f"{_some(names[pk] for pk in maps)} "
                f"{'is' if len(maps) == 1 else 'are'} not marked ready"
            ),
            hint=(
                f"{_count(count, 'run')} on {'it' if len(maps) == 1 else 'them'} "
                f"{'starts' if count == 1 else 'start'} soon, the first at "
                f"{self._at(first.start_time)}. Check the map on the field, then mark it ready."
            ),
            url=self._url("stage_maps", first.stage),
            cap=Cap.LEAGUE_CONFIGURE,
            stage=first.stage,
            due=first.start_time,
        )

    def draft_stage(self):
        first = {}
        for run in self._soon(DRAFT_STAGE):
            if run.stage.status == Stage.Status.DRAFT:
                first.setdefault(run.stage_id, run)
        if not first:
            return None
        run = next(iter(first.values()))
        names = _some(run.stage.name for run in first.values())
        return self._item(
            DRAFT_STAGE,
            first,
            title=f"{names} ({self.league.abbrev}) {'is still a draft' if len(first) == 1 else 'are still drafts'}",
            hint=(
                f"The first run starts at {self._at(run.start_time)}. Until the stage is open, teams "
                "and visitors do not see its runs, and nobody is reminded of them."
            ),
            url=self._url("stage", run.stage),
            cap=Cap.LEAGUE_CONFIGURE,
            stage=run.stage,
            due=run.start_time,
        )

    def clash(self):
        moves = [
            RunMove(
                run=run,
                start=run.start_time,
                end=run.start_time + run.length_with(self.data.limits[run.stage_id]),
                location=run.field,
                judges={seat.user_id: seat.user for seat in _judges(run)},
                resized=True,  # checked against the hours too
                label=f"run {run.reference}",
            )
            for run in self.to_come
        ]
        if not moves:
            return None
        verdicts = evaluate_run_moves(self.league, moves, exclude_runs=[m.run.pk for m in moves])
        lines, problems = {}, []
        for move, verdict in zip(moves, verdicts, strict=True):
            found = [each for each in verdict.found if each[0] in PROBLEMS]
            if not found and not verdict.refused:
                continue
            run = move.run
            lines[run] = verdict.refused + [text for _kind, text, _thing in found]
            # What is wrong where, not the sentences: a rename or the other run's start is no new
            # problem, another run in the way is.
            things = sorted({f"{kind} {thing}" for kind, _text, thing in found})
            where = [str(run.start_time), str(run.field_id)]
            problems.append(f"{run.pk}:{_digest([*where, *things])}")
        if not lines:
            return None
        run = next(iter(lines))
        more = len(lines) - 1
        return self._item(
            CLASH,
            problems,
            title=(
                f"{_count(len(lines), 'run')} of {self.league.abbrev} "
                f"{'has' if len(lines) == 1 else 'have'} a problem on the schedule"
            ),
            hint=(
                f"Run {run.reference}: {' '.join(dict.fromkeys(lines[run]))}"
                + (f" And {_count(more, 'more run')}." if more else "")
                + " Change the schedule, or dismiss this if it is intended."
            ),
            url=self._run_page(run),
            cap=Cap.SCHEDULE_EDIT,
            due=run.start_time,
        )

    def missing_runs(self):
        start = self.ctx.event_start
        if self.ctx.now < start - self.ctx.rules.before(MISSING_RUNS, self.league):
            return None
        untimed = [
            run
            for run in self.runs
            if run.start_time is None and run.status == RescueRun.Status.PENDING
        ]
        teams = self.data.teams.get(self.league.pk, {})
        parts, problems, stage = [], [], None
        if untimed:
            verb = "has" if len(untimed) == 1 else "have"
            parts.append(f"{_count(len(untimed), 'run')} {verb} no time")
            problems += [f"time:{run.pk}" for run in untimed]
            stage = untimed[0].stage
        for round_, runs in self._rounds():
            missing = [name for pk, name in teams.items() if pk not in {r.team_id for r in runs}]
            if missing and any(run.status in RescueRun.OPEN_STATUSES for run in runs):
                verb = "has" if len(missing) == 1 else "have"
                parts.append(f"{_some(missing)} {verb} no run in {self._round_name(round_, runs)}")
                # By round: whoever dismisses it says that the round is for some teams only.
                problems.append(f"round:{round_.pk}")
                stage = stage or runs[0].stage
        if not parts:
            return None
        return self._item(
            MISSING_RUNS,
            problems,
            title=f"Complete the runs of {self.league.abbrev}",
            hint=f"{'; '.join(parts)}. Dismiss this if a round is for some teams only.",
            url=self._runs_page(stage, status=RescueRun.Status.PENDING),
            cap=Cap.SCHEDULE_EDIT,
            required=False,
            due=start,
        )

    def old_rules(self):
        found = {stage: old for stage in self.stages if (old := self.data.old_rules.get(stage.pk))}
        if not found:
            return None
        stage = next(iter(found))
        count = sum(old.count for old in found.values())
        return self._item(
            OLD_RULES,
            # With the rules: it comes back when they change again.
            [f"{stage.pk}:{old.current[:12]}" for stage, old in found.items()],
            title=f"{_count(count, 'run')} of {self.league.abbrev} "
            f"{'was' if count == 1 else 'were'} scored with older rules",
            hint=(
                f"The rules of {_some(stage.name for stage in found)} changed since. Score "
                f"{'it' if count == 1 else 'them'} again, or dismiss this to keep "
                f"{'the score' if count == 1 else 'the scores'}."
            ),
            url=self._url("stage_rescore", stage),
            cap=Cap.LEAGUE_CONFIGURE,
            stage=stage,
            due=self.ctx.now,
        )

    def unpublished(self):
        rounds = [
            (round_, runs)
            for round_, runs in self._rounds()
            if (runs[0].stage_id, round_.pk) not in self.data.published
            and all(run.status in RescueRun.FINISHED_STATUSES for run in runs)
        ]
        if not rounds:
            return None
        names = _some(self._round_name(round_, runs) for round_, runs in rounds)
        return self._item(
            UNPUBLISHED,
            [round_.pk for round_, _runs in rounds],
            title=f"{names} of {self.league.abbrev} {'is' if len(rounds) == 1 else 'are'} not public",
            hint="Every run has a score. Tick the round under Published rounds, or dismiss this.",
            url=reverse("rescue:ranking_runs", kwargs={"slug": self.ctx.tournament.slug})
            + f"?league={self.league.pk}&once=1",
            cap=Cap.LEAGUE_CONFIGURE,
            required=False,
        )

    def _round_name(self, round_, runs) -> str:
        """With the stage when the league has several: each of them has an R1."""
        return round_.name if len(self.stages) == 1 else f"{runs[0].stage.name} {round_.name}"

    def _rounds(self) -> list[tuple]:
        """``[(round, its runs with a team)]``, in the order of their first run."""
        by_round = defaultdict(list)
        for run in self.runs:
            if run.round_id is not None and run.team_id is not None:
                by_round[run.round].append(run)
        return list(by_round.items())


def _count(number: int, noun: str) -> str:
    return f"{number} {noun}{'' if number == 1 else 's'}"


def _some(names: Iterable[str]) -> str:
    """ "A, B and C", or "A, B, C and 4 more"."""
    names = list(names)
    if len(names) > SHOWN:
        return f"{', '.join(names[:SHOWN])} and {len(names) - SHOWN} more"
    return " and ".join([", ".join(names[:-1]), names[-1]] if len(names) > 1 else names)


def _digest(lines) -> str:
    return hashlib.sha1("\n".join(lines).encode()).hexdigest()[:12]
