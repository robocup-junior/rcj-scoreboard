"""One resolver for "may this robot take the field, and what is missing?".

Everything that shows or enforces inspection asks here: the dashboard, the team list, Enter
results, the match page and the referee API. The rules depend on the league's mode, which the
league's active inspection points decide (``LeagueInspection.mode``: the strictest one wins,
"before each match" over "every tournament day" over "once"):

- ``once``: the robot's latest inspection counts for the rest of the event.
- ``daily``: each day needs its own inspection.
- ``every_game``: each robot needs a full inspection recorded for that occasion (a match or run;
  the sport names it, ``match:12``).

In every mode an open Conditional on the robot's latest inspection blocks it (it carries over
until cleared or replaced by a newer inspection), and a robot above ``robots_per_team`` is
ignored. A team can take the field when any fielded robot can; with no setup nothing is
enforced. Forfeits and withdrawals are never blocked: this only describes who may take the field.

Which occasions exist, and the gate on a match, belong to the sport (soccer:
``soccer.inspection_gate``); this module only knows occasion keys.
"""

from __future__ import annotations

import dataclasses
import datetime
from dataclasses import dataclass
from enum import StrEnum

from inspection.service import robots_per_team
from inspection.sports import hooks_for, occasion_starts


class Need(StrEnum):
    INSPECTION = "inspection"  # once: never inspected
    INSPECTION_TODAY = "inspection_today"  # daily: nothing on the occasion's date
    FAILED = "failed"  # the inspection that counts is Fail
    CONDITIONS = "conditions"  # the latest inspection is an open Conditional
    PREGAME_INSPECTION = "pregame_inspection"  # every game: none recorded for this occasion


NEED_TEXT = {
    Need.INSPECTION: "not inspected",
    Need.INSPECTION_TODAY: "not inspected today",
    Need.FAILED: "failed its inspection",
    Need.CONDITIONS: "has open conditions",
    Need.PREGAME_INSPECTION: "needs an inspection before this {noun}",
}

# Worst first, for the team rollup.
STATUS_RANK = ("missing", "failed", "conditional", "pregame", "ok")


def worst_status(statuses) -> str:
    present = set(statuses)
    return next((status for status in STATUS_RANK if status in present), "ok")


@dataclass(frozen=True)
class RobotClearance:
    number: int
    robot_id: int | None
    name: str
    inspection: object | None  # the record that counts (latest on or before the date)
    open_conditions: tuple  # every condition of an open Conditional, met or not
    pregame_inspected: bool | None  # None outside every_game
    needs: tuple
    status: str  # "ok" | "conditional" | "failed" | "missing" | "pregame" (display)
    note: str = ""  # the notes of the inspection recorded on the date itself

    @property
    def can_play(self) -> bool:
        return not self.needs

    def reasons_for(self, noun: str = "match") -> str:
        """The needs in words; ``noun`` names the occasion ("match", "run")."""
        return ", ".join(NEED_TEXT[need].format(noun=noun) for need in self.needs)

    @property
    def reasons(self) -> str:
        return self.reasons_for()


@dataclass(frozen=True)
class TeamClearance:
    team: object
    mode: str | None  # None: no setup, nothing is enforced
    date: datetime.date
    robots: tuple
    side: str = ""
    occasion: str = ""
    on_missing: str = "block"  # the league's LeagueInspection.OnMissing
    occasion_noun: str = "match"  # what the sport calls an occasion (InspectionHooks.occasion_noun)
    single_robot: bool = False  # one robot per team, sport opted in: "the robot", not "robot 1"

    def robot_name(self, robot) -> str:
        return "the robot" if self.single_robot else f"robot {robot.number}"

    @property
    def can_play(self) -> bool:
        return self.mode is None or self.ignores or any(robot.can_play for robot in self.robots)

    @property
    def blocked(self) -> bool:
        """No robot may play and the league blocks (a warning league never stops a team)."""
        return not self.can_play and self.on_missing == "block"

    @property
    def warns(self) -> bool:
        """The league only warns and some fielded robot is not cleared."""
        return self.on_missing == "warn" and bool(self.cant_play)

    @property
    def status(self) -> str:
        if self.mode is None:
            return "missing"
        return worst_status(robot.status for robot in self.robots) if self.robots else "missing"

    @property
    def ignores(self) -> bool:
        """The league ignores a missing inspection: robots keep their status, nothing is
        blocked, warned about or asked for."""
        return self.on_missing == "ignore"

    @property
    def cant_play(self) -> tuple:
        """The fielded robots that may not play (all of them when the team is blocked); none in
        a league that ignores missing inspections."""
        if self.ignores:
            return ()
        return tuple(robot for robot in self.robots if not robot.can_play)

    @property
    def label(self) -> str:
        """The short marker on Enter results."""
        if not self.cant_play:
            return ""
        if self.warns:
            if any(Need.CONDITIONS in robot.needs for robot in self.cant_play):
                return "Confirm conditions"
            return f"Inspection due: {self._robots()}"
        if self.can_play:
            return f"Robot {self.cant_play[0].number} blocked"
        if any(Need.CONDITIONS in robot.needs for robot in self.cant_play):
            return "Blocked: confirm conditions"
        return f"Inspection due: {self._robots()}"

    def _robots(self) -> str:
        return ", ".join(self.robot_name(robot) for robot in self.cant_play)

    @property
    def message(self) -> str:
        if not self.cant_play:
            return ""
        parts = "; ".join(
            f"{self.robot_name(r)} {r.reasons_for(self.occasion_noun)}" for r in self.cant_play
        )
        if self.blocked:
            return f"{self.team.name} cannot play: {parts}."
        if self.warns or not self.can_play:
            return f"{self.team.name}: {parts}."
        return f"{self.team.name}: {parts}; it may not play."


@dataclass(frozen=True)
class Request:
    """One question for the resolver: ``team`` on ``date``, at ``occasion`` when it has one.

    ``occasion_start`` is when that occasion starts (None: unscheduled); ``sport`` names the
    hooks that can tell when the occasions of recorded inspections started.
    """

    key: object
    team: object
    profile: object
    date: datetime.date
    side: str = ""
    occasion: str = ""
    occasion_start: datetime.datetime | None = None
    sport: str = ""
    mode: str | None = None  # the setup's mode, read once per resolve


def _with_modes(requests) -> list:
    """``requests`` with each setup's mode filled in (read once per setup). A setup whose
    league has no active point counts as no setup; one that ignores missing inspections keeps
    its mode (the clearance neutralises the block and the warning)."""
    modes = {}
    out = []
    for r in requests:
        if r.profile is None:
            out.append(r)
            continue
        key = id(r.profile)
        if key not in modes:
            modes[key] = r.profile.mode
        out.append(
            dataclasses.replace(r, mode=modes[key])
            if modes[key] is not None
            else dataclasses.replace(r, profile=None)
        )
    return out


def occasion_clearances(requests) -> dict:
    """``{request.key: TeamClearance}`` for ``requests`` in a constant number of queries."""
    from inspection.models import Inspection, InspectionCondition, Robot

    requests = _with_modes(list(requests))
    profiled = [r for r in requests if r.profile is not None]
    team_ids = {r.team.pk for r in profiled}
    robots = {}
    if team_ids:
        for robot in Robot.objects.filter(team_id__in=team_ids):
            robots.setdefault(robot.team_id, {})[robot.number] = robot
    by_robot = {}
    open_ids = []
    if team_ids:
        max_date = max(r.date for r in profiled)
        for inspection in (
            Inspection.objects.filter(robot__team_id__in=team_ids, inspection_date__lte=max_date)
            .select_related("checklist_version__checklist")
            .order_by("robot_id", "-inspection_date", "-pk")
        ):
            by_robot.setdefault(inspection.robot_id, []).append(inspection)
            if inspection.is_open_conditional:
                open_ids.append(inspection.pk)
    # When each occasion a record was made for starts (one lookup per sport, only if there are
    # such records).
    attach_occasion_starts(
        (i for rows in by_robot.values() for i in rows), {r.sport for r in profiled if r.sport}
    )
    conditions = {}
    if open_ids:
        for condition in (
            InspectionCondition.objects.filter(inspection_id__in=open_ids)
            .select_related("met_by")
            .order_by("inspection_id", "position", "id")
        ):
            conditions.setdefault(condition.inspection_id, []).append(condition)
    occasions = {r.occasion for r in profiled if r.occasion and r.mode == "every_game"}
    pregame = {}
    if occasions:
        for inspection in Inspection.objects.filter(occasion__in=occasions):
            pregame[(inspection.robot_id, inspection.occasion)] = inspection

    out = {}
    for req in requests:
        if req.profile is None:
            out[req.key] = TeamClearance(req.team, None, req.date, (), req.side, req.occasion)
            continue
        hooks = hooks_for(req.sport)
        out[req.key] = TeamClearance(
            req.team,
            req.mode,
            req.date,
            tuple(
                _robot_clearance(
                    req, number, robots.get(req.team.pk, {}), by_robot, conditions, pregame
                )
                for number in range(1, robots_per_team(req.profile) + 1)
            ),
            req.side,
            req.occasion,
            req.profile.on_missing,
            hooks.noun if hooks else "match",
            robots_per_team(req.profile) == 1 and bool(hooks and hooks.names_single_robot),
        )
    return out


def _counts_for(inspection, occasion: str, occasion_start) -> bool:
    """Whether ``inspection`` can carry over to ``occasion`` (its key; ``""``: none), which
    starts at ``occasion_start``.

    A record made for an occasion later than this one (registered ahead of time) must not block
    an earlier one, even on the same day; one for this or an earlier occasion does.
    """
    if not inspection.occasion or not occasion or inspection.occasion == occasion:
        return True
    start = inspection.occasion_start
    if start is None or occasion_start is None:
        return False
    return start <= occasion_start


def attach_occasion_starts(inspections, sports) -> None:
    """Set ``occasion_start`` on each of ``inspections``: when the occasion it was made for
    starts (None: no occasion or unscheduled). One lookup per sport, only if any is tied."""
    inspections = list(inspections)
    tied = {i.occasion for i in inspections if i.occasion}
    starts = {}
    if tied:
        for sport in sports:
            starts.update(occasion_starts(sport, tied))
    for inspection in inspections:
        inspection.occasion_start = starts.get(inspection.occasion)


def latest_counting(history, date, occasion: str = "", occasion_start=None):
    """The newest of ``history`` (newest first, with ``occasion_start`` attached) made on or
    before ``date`` that counts for ``occasion``: what the rules start from."""
    return next(
        (
            i
            for i in history
            if i.inspection_date <= date and _counts_for(i, occasion, occasion_start)
        ),
        None,
    )


@dataclass(frozen=True)
class Judgment:
    needs: tuple
    status: str  # "ok" | "conditional" | "failed" | "missing" | "pregame"
    latest: object | None  # the record the rules start from
    counted: object | None  # the record that counts (for an occasion: the one made for it)
    pregame_inspected: bool | None  # None outside every_game


def judge(
    mode, history, date, occasion="", occasion_start=None, recorded=None, blocking=None
) -> Judgment:
    """The one rule: what a robot with the inspections ``history`` (newest first) still needs
    under ``mode`` on ``date`` (for ``occasion``, the key of the occasion it starts at
    ``occasion_start``). ``recorded`` is the inspection made for that very occasion, which
    every-game mode asks for. An open Conditional on ``blocking`` (default: the latest that
    counts) blocks in every mode: it carries over until cleared or replaced. The gate and the
    hub's per-point status both ask here."""
    from inspection.models import Inspection, LeagueInspection

    Mode = LeagueInspection.Mode
    latest = latest_counting(history, date, occasion, occasion_start)
    blocker = latest if blocking is None else blocking
    needs = []
    pregame_inspected = None
    counted = latest

    if blocker is not None and blocker.is_open_conditional:
        needs.append(Need.CONDITIONS)
    elif mode == Mode.EVERY_GAME:
        pregame_inspected = recorded is not None
        counted = recorded
        if recorded is None:
            needs.append(Need.PREGAME_INSPECTION)
        elif recorded.result == Inspection.Result.FAIL:
            needs.append(Need.FAILED)
    elif latest is None:
        needs.append(Need.INSPECTION if mode == Mode.ONCE else Need.INSPECTION_TODAY)
    elif latest.result == Inspection.Result.FAIL:
        if mode == Mode.ONCE or latest.inspection_date == date:
            needs.append(Need.FAILED)
        else:
            needs.append(Need.INSPECTION_TODAY)
    elif mode == Mode.DAILY and latest.inspection_date < date:
        needs.append(Need.INSPECTION_TODAY)

    if Need.CONDITIONS in needs:
        status = "conditional"
    elif Need.FAILED in needs:
        status = "failed"
    elif Need.INSPECTION in needs or Need.INSPECTION_TODAY in needs:
        status = "missing"
    elif Need.PREGAME_INSPECTION in needs:
        status = "pregame"
    else:
        status = "ok"
    return Judgment(tuple(needs), status, latest, counted, pregame_inspected)


def _robot_clearance(req, number, robots, by_robot, conditions, pregame) -> RobotClearance:
    robot = robots.get(number)
    history = by_robot.get(robot.pk, []) if robot else []
    recorded = pregame.get((robot.pk, req.occasion)) if robot and req.occasion else None
    j = judge(req.mode, history, req.date, req.occasion, req.occasion_start, recorded)
    open_conditions = tuple(conditions.get(j.latest.pk, ())) if Need.CONDITIONS in j.needs else ()
    shown = j.counted if j.counted is not None else j.latest
    return RobotClearance(
        number=number,
        robot_id=robot.pk if robot else None,
        name=robot.name if robot else "",
        inspection=shown,
        open_conditions=open_conditions,
        pregame_inspected=j.pregame_inspected,
        needs=j.needs,
        status=j.status,
        note=(shown.notes or "") if shown and shown.inspection_date == req.date else "",
    )


def resolve_days(items) -> dict:
    """``{(team_id, date): TeamClearance}`` for ``(team_id, date, team, profile)`` items."""
    items = list(items)
    return occasion_clearances(
        Request((tid, date), team, profile, date) for tid, date, team, profile in items
    )


def day_clearances(teams, profile, date) -> dict:
    """``{team_id: TeamClearance}`` for ``teams`` of one league on ``date`` (no occasion).

    In every-game mode there is no occasion to look at: robots read "pregame" ("Inspection
    before each match") unless something else blocks them.
    """
    teams = list(teams)
    return occasion_clearances(Request(team.pk, team, profile, date) for team in teams)


def block_message(blocks) -> str:
    return " ".join(block.message for block in blocks)
