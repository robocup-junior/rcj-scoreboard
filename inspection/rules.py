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

from core.models import tournament_tz
from inspection.service import robots_per_team, tournament_today
from inspection.sports import occasion_starts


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
    Need.PREGAME_INSPECTION: "needs an inspection before this match",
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

    @property
    def reasons(self) -> str:
        return ", ".join(NEED_TEXT[need] for need in self.needs)


@dataclass(frozen=True)
class TeamClearance:
    team: object
    mode: str | None  # None: no setup, nothing is enforced
    date: datetime.date
    robots: tuple
    side: str = ""
    occasion: str = ""
    on_missing: str = "block"  # the league's LeagueInspection.OnMissing

    @property
    def can_play(self) -> bool:
        return self.mode is None or any(robot.can_play for robot in self.robots)

    @property
    def blocked(self) -> bool:
        """No robot may play and the league blocks (a warning league never stops a team)."""
        return not self.can_play and self.on_missing == "block"

    @property
    def gate(self) -> str:
        """``"none"`` (nothing inspected), ``"ok"``, else the league's ``on_missing``."""
        if self.mode is None:
            return "none"
        return "ok" if self.can_play else self.on_missing

    @property
    def status(self) -> str:
        if self.mode is None:
            return "missing"
        return worst_status(robot.status for robot in self.robots) if self.robots else "missing"

    @property
    def cant_play(self) -> tuple:
        """The fielded robots that may not play (all of them when the team is blocked)."""
        return tuple(robot for robot in self.robots if not robot.can_play)

    @property
    def label(self) -> str:
        """The short marker on Enter results."""
        if not self.cant_play:
            return ""
        if self.can_play:
            return f"Robot {self.cant_play[0].number} blocked"
        if any(Need.CONDITIONS in robot.needs for robot in self.cant_play):
            return "Blocked: confirm conditions"
        robots = ", ".join(f"robot {robot.number}" for robot in self.cant_play)
        return f"Inspection due: {robots}"

    @property
    def message(self) -> str:
        if not self.cant_play:
            return ""
        parts = "; ".join(f"robot {r.number} {r.reasons}" for r in self.cant_play)
        if self.blocked:
            return f"{self.team.name} cannot play: {parts}."
        if not self.can_play:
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
    league has no active point, or ignores missing inspections, counts as no setup."""
    modes = {}
    out = []
    for r in requests:
        if r.profile is None:
            out.append(r)
            continue
        key = id(r.profile)
        if key not in modes:
            modes[key] = None if r.profile.on_missing == "ignore" else r.profile.mode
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
    tied = {i.occasion for rows in by_robot.values() for i in rows if i.occasion}
    starts = {}
    if tied:
        for sport in {r.sport for r in profiled if r.sport}:
            starts.update(occasion_starts(sport, tied))
    for rows in by_robot.values():
        for i in rows:
            i.occasion_start = starts.get(i.occasion)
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
        )
    return out


def _counts_for(inspection, req) -> bool:
    """Whether ``inspection`` can carry over to the occasion of ``req``.

    A record made for an occasion later than this one (registered ahead of time) must not block
    an earlier one, even on the same day; one for this or an earlier occasion does.
    """
    if not inspection.occasion or not req.occasion or inspection.occasion == req.occasion:
        return True
    start = inspection.occasion_start
    if start is None or req.occasion_start is None:
        return False
    return start <= req.occasion_start


def _robot_clearance(req, number, robots, by_robot, conditions, pregame) -> RobotClearance:
    from inspection.models import Inspection, LeagueInspection

    mode = req.mode
    Mode = LeagueInspection.Mode
    robot = robots.get(number)
    history = by_robot.get(robot.pk, []) if robot else []
    latest = next(
        (i for i in history if i.inspection_date <= req.date and _counts_for(i, req)),
        None,
    )
    needs = []
    open_conditions = ()
    pregame_inspected = None
    counted = latest

    if latest is not None and latest.is_open_conditional:
        needs.append(Need.CONDITIONS)
        open_conditions = tuple(conditions.get(latest.pk, ()))
    elif mode == Mode.EVERY_GAME:
        recorded = pregame.get((robot.pk, req.occasion)) if robot and req.occasion else None
        pregame_inspected = recorded is not None
        counted = recorded
        if recorded is None:
            needs.append(Need.PREGAME_INSPECTION)
        elif recorded.result == Inspection.Result.FAIL:
            needs.append(Need.FAILED)
    elif latest is None:
        needs.append(Need.INSPECTION if mode == Mode.ONCE else Need.INSPECTION_TODAY)
    elif latest.result == Inspection.Result.FAIL:
        if mode == Mode.ONCE or latest.inspection_date == req.date:
            needs.append(Need.FAILED)
        else:
            needs.append(Need.INSPECTION_TODAY)
    elif mode == Mode.DAILY and latest.inspection_date < req.date:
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
    shown = counted if counted is not None else latest
    return RobotClearance(
        number=number,
        robot_id=robot.pk if robot else None,
        name=robot.name if robot else "",
        inspection=shown,
        open_conditions=open_conditions,
        pregame_inspected=pregame_inspected,
        needs=tuple(needs),
        status=status,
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


def gate_for(team, occasion) -> str:
    """What the team's league makes of its robots at ``occasion`` (an ``Occasion`` or None).

    ``"none"`` when the league has no active point or ignores missing inspections, ``"ok"``
    when the team is cleared, else the league's ``on_missing`` (``"warn"`` or ``"block"``).
    """
    from inspection.models import LeagueInspection

    league = team.league
    tournament = league.tournament
    start = occasion.starts_at if occasion else None
    date = (
        start.astimezone(tournament_tz(tournament)).date()
        if start
        else tournament_today(tournament)
    )
    request = Request(
        team.pk,
        team,
        LeagueInspection.objects.filter(league=league).first(),
        date,
        occasion=occasion.key if occasion else "",
        occasion_start=start,
        sport=league.league_type,
    )
    return occasion_clearances([request])[team.pk].gate


def block_message(blocks) -> str:
    return " ".join(block.message for block in blocks)
