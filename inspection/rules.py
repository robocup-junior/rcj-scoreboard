"""One resolver for "may this robot take the field, and what is missing?".

Everything that shows or enforces inspection asks here: the dashboard, the team list, Enter
results, the match page and the referee API. A robot is judged once per active inspection point of
its league (ruling 29), each in the mode of the point's moment, over the inspections recorded at
that point (``judge_point``); the robot needs what any point needs:

- ``once``: the robot's latest inspection of the point counts for the rest of the event.
- ``daily``: each day needs its own inspection of the point.
- ``every_game`` ("before each"): each robot needs a full inspection recorded for that occasion
  (a match or run; the sport names it, ``match:12``).

An open Conditional on the robot's latest inspection (at any point) blocks it (it carries over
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
from inspection.sports import NEUTRAL_NOUN, hooks_for, occasion_starts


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

# The same needs once the occasion was played: the message after its result is saved (#949).
NEED_TEXT_PLAYED = {
    Need.INSPECTION: "was not inspected",
    Need.INSPECTION_TODAY: "was not inspected that day",
    Need.FAILED: "had failed its inspection",
    Need.CONDITIONS: "had open conditions",
    Need.PREGAME_INSPECTION: "was not inspected before this {noun}",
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
    def cleared(self) -> bool:
        """Cleared to play by a Conditional whose conditions were met or cleared."""
        return self.status == "ok" and self.inspection is not None and self.inspection.is_cleared

    def reasons_for(self, noun: str) -> str:
        """The needs in words; ``noun`` names the occasion (the sport's: "match", "run")."""
        return ", ".join(NEED_TEXT[need].format(noun=noun) for need in self.needs)

    def played_reasons_for(self, noun: str) -> str:
        """``reasons_for`` after the occasion was played."""
        return ", ".join(NEED_TEXT_PLAYED[need].format(noun=noun) for need in self.needs)


@dataclass(frozen=True)
class TeamClearance:
    team: object
    mode: str | None  # None: no setup, nothing is enforced
    date: datetime.date
    robots: tuple
    side: str = ""
    occasion: str = ""
    on_missing: str = "block"  # the league's LeagueInspection.OnMissing
    occasion_noun: str = NEUTRAL_NOUN  # what the sport calls an occasion (``OccasionKind.noun``)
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

    @property
    def played_message(self) -> str:
        """``message`` for an occasion that was played all the same: what was missing, in the
        past tense (a result is never refused for an inspection)."""
        if not self.cant_play:
            return ""
        parts = "; ".join(
            f"{self.robot_name(r)} {r.played_reasons_for(self.occasion_noun)}"
            for r in self.cant_play
        )
        if self.blocked:
            return f"{self.team.name} played without a robot cleared to play: {parts}."
        return f"{self.team.name}: {parts}."


@dataclass(frozen=True)
class Request:
    """One question for the resolver: ``team`` on ``date``, at ``occasion`` when it has one.

    ``occasion_start`` is when that occasion starts (None: unscheduled); ``sport`` names the
    hooks that can tell when the occasions of recorded inspections started. ``points`` are the
    inspection points asked (None: the league's active ones, read once per resolve).
    """

    key: object
    team: object
    profile: object
    date: datetime.date
    side: str = ""
    occasion: str = ""
    occasion_start: datetime.datetime | None = None
    sport: str = ""
    points: tuple | None = None
    mode: str | None = None  # what the points add up to, set by ``_with_points``


def _with_points(requests) -> list:
    """``requests`` with their points and the mode those add up to filled in (one query for all
    leagues). A setup whose league has no active point counts as no setup; one that ignores
    missing inspections keeps its points (the clearance neutralises the block and the
    warning)."""
    from inspection.models import InspectionPoint, LeagueInspection

    wanted = {r.profile.league_id for r in requests if r.profile is not None and r.points is None}
    live: dict[int, list] = {}
    if wanted:
        for point in InspectionPoint.objects.filter(league_id__in=wanted, active=True).order_by(
            "order", "pk"
        ):
            live.setdefault(point.league_id, []).append(point)
    out = []
    for r in requests:
        if r.profile is None:
            out.append(r)
            continue
        points = tuple(live.get(r.profile.league_id, ()) if r.points is None else r.points)
        mode = LeagueInspection.mode_of_moments({p.moment for p in points})
        out.append(
            dataclasses.replace(r, points=points, mode=mode)
            if mode is not None
            else dataclasses.replace(r, profile=None)
        )
    return out


def occasion_clearances(requests) -> dict:
    """``{request.key: TeamClearance}`` for ``requests`` in a constant number of queries."""
    from inspection.models import Inspection, InspectionCondition, Robot

    requests = _with_points(list(requests))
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
            .select_related("point", "checklist_version__checklist")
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
    occasions = {r.occasion for r in profiled if r.occasion and r.mode == "every_game"}
    pregame = {}
    if occasions:
        for inspection in Inspection.objects.filter(occasion__in=occasions):
            pregame[(inspection.robot_id, inspection.occasion)] = inspection
            if inspection.is_open_conditional:
                open_ids.append(inspection.pk)
    conditions = {}
    if open_ids:
        for condition in (
            InspectionCondition.objects.filter(inspection_id__in=open_ids, replaced_at__isnull=True)
            .select_related("met_by")
            .order_by("inspection_id", "position", "id")
        ):
            conditions.setdefault(condition.inspection_id, []).append(condition)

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
            hooks.noun if hooks else NEUTRAL_NOUN,
            robots_per_team(req.profile) == 1 and bool(hooks and hooks.names_single_robot),
        )
    return out


def _counts_for(inspection, occasion: str, occasion_start) -> bool:
    """Whether ``inspection`` can carry over to ``occasion`` (its key; ``""``: none), which
    starts at ``occasion_start``.

    A record made for an occasion later than this one (registered ahead of time) must not block
    an earlier one, even on the same day; one for this or an earlier occasion does. An Extra
    inspection counts for none.
    """
    if inspection.is_extra:
        return False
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


def _newer(inspection, other) -> bool:
    """Whether ``inspection`` was recorded after ``other`` (None: nothing to compare with)."""
    if other is None:
        return True
    return (inspection.inspection_date, inspection.pk) > (other.inspection_date, other.pk)


def blocking_record(history, date, occasion="", occasion_start=None, recorded=None):
    """The record whose open Conditional blocks every point: the newest of ``history`` that
    counts on ``date``, or ``recorded`` (the occasion's own record) when it is newer. That one
    can be made after the occasion's day (a run left over from yesterday, inspected today),
    which the history up to ``date`` does not hold; it replaces an older open Conditional for
    every point, as on the occasion's day."""
    latest = latest_counting(history, date, occasion, occasion_start)
    return recorded if recorded is not None and _newer(recorded, latest) else latest


@dataclass(frozen=True)
class Judgment:
    needs: tuple
    status: str  # "ok" | "conditional" | "failed" | "missing" | "pregame"
    latest: object | None  # the record the rules start from
    counted: object | None  # the record that counts (for an occasion: the one made for it)
    pregame_inspected: bool | None  # None outside every_game
    blocker: object | None = None  # the open Conditional behind CONDITIONS, if any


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
    if mode == Mode.EVERY_GAME and recorded is not None and _newer(recorded, blocker):
        # The occasion's own record when it is the newer one, even one made after the
        # occasion's day (a run left over from yesterday, inspected today), which the history
        # up to ``date`` does not hold. A newer record replaces an older open Conditional.
        blocker = recorded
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
    return Judgment(
        tuple(needs),
        status,
        latest,
        counted,
        pregame_inspected,
        blocker if Need.CONDITIONS in needs else None,
    )


def belongs(inspection, point) -> bool:
    """Whether ``inspection`` counts for ``point`` (ruling 29). One recorded at a "once" or
    "daily" point counts for that point only; one made for an occasion counts for the league's
    "before each" points (occasions have one flow, recorded at the first of them)."""
    if point.moment == point.Moment.BEFORE_EACH:
        return bool(inspection.occasion)
    return not inspection.occasion and inspection.point_id == point.pk


def judge_point(
    point,
    history,
    date,
    occasion="",
    occasion_start=None,
    *,
    recorded=None,
    blocking=None,
    once_without_occasion=False,
) -> Judgment:
    """``judge`` for one inspection ``point``: asked in the mode of its moment over the
    inspections of ``history`` that belong to it. A "before each" point asks for the inspection
    made for ``occasion`` (``recorded``, else found in ``history``); with no occasion it asks
    for one all the same, or, with ``once_without_occasion`` (the hub: nothing to come), counts
    the latest like "once". ``blocking`` is the inspection whose open Conditional blocks every
    point (default: the latest of the point's own)."""
    from inspection.models import LeagueInspection

    mine = [i for i in history if belongs(i, point)]
    mode = LeagueInspection.mode_of_moments({point.moment})
    if point.moment == point.Moment.BEFORE_EACH:
        if not occasion and once_without_occasion:
            mode = LeagueInspection.Mode.ONCE
        elif occasion and recorded is None:
            recorded = next((i for i in mine if i.occasion == occasion), None)
    return judge(mode, mine, date, occasion, occasion_start, recorded, blocking)


def _robot_clearance(req, number, robots, by_robot, conditions, pregame) -> RobotClearance:
    """One robot's clearance: its inspections judged once per active point of the league and
    the answers added up (a need of any point is a need of the robot; the status is the worst)."""
    robot = robots.get(number)
    history = by_robot.get(robot.pk, []) if robot else []
    recorded = pregame.get((robot.pk, req.occasion)) if robot and req.occasion else None
    blocking = blocking_record(history, req.date, req.occasion, req.occasion_start, recorded)
    judgments = [
        judge_point(
            point,
            history,
            req.date,
            req.occasion,
            req.occasion_start,
            recorded=recorded,
            blocking=blocking,
        )
        for point in req.points
    ]
    needs = tuple(dict.fromkeys(need for j in judgments for need in j.needs))
    if Need.CONDITIONS in needs:
        # The open Conditional that blocks: an occasion's own record when ``judge`` chose it
        # (one made after the occasion's day, say), else the latest that counts.
        shown = next((j.blocker for j in judgments if j.blocker is not None), blocking)
        open_conditions = tuple(conditions.get(shown.pk, ()))
    else:
        counted = [j.counted if j.counted is not None else j.latest for j in judgments]
        shown = max(
            (i for i in counted if i is not None),
            key=lambda i: (i.inspection_date, i.pk),
            default=None,
        )
        open_conditions = ()
    return RobotClearance(
        number=number,
        robot_id=robot.pk if robot else None,
        name=robot.name if robot else "",
        inspection=shown,
        open_conditions=open_conditions,
        pregame_inspected=next(
            (j.pregame_inspected for j in judgments if j.pregame_inspected is not None), None
        ),
        needs=needs,
        status=worst_status(j.status for j in judgments),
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


def played_message(blocks) -> str:
    """What to say about ``blocks`` once the result is saved (``""`` without blocks)."""
    if not blocks:
        return ""
    played = " ".join(block.played_message for block in blocks)
    return f"{played} The result is saved as entered."
