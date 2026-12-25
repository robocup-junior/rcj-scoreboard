"""One resolver for "may this robot take the field, and what is missing?".

Everything that shows or enforces inspection asks here: the dashboard, the team list, Enter
results, the match page and the referee API. A robot is judged once per active inspection point of
its league, over the inspections recorded at that point (``judge_points``); the robot needs what
any point needs:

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

from django.db.models import Q

from inspection.sports import Occasion, occasion_starts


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

STATUS_OF_NEED = {
    None: "ok",
    Need.INSPECTION: "missing",
    Need.INSPECTION_TODAY: "missing",
    Need.FAILED: "failed",
    Need.CONDITIONS: "conditional",
    Need.PREGAME_INSPECTION: "pregame",
}

# The order inspections were recorded in, newest first; ``recorded_key`` is its twin in Python. An
# inspection of the same point and day (or occasion) records the row again and stamps
# ``created_at`` anew, so the pk alone does not say which one is the latest.
NEWEST_FIRST = ("-inspection_date", "-created_at", "-pk")


def recorded_key(inspection) -> tuple:
    return (inspection.inspection_date, inspection.created_at, inspection.pk)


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


@dataclass(frozen=True)
class TeamClearance:
    team: object
    mode: str | None  # None: no setup, nothing is enforced
    date: datetime.date
    robots: tuple
    side: str = ""
    on_missing: str = "block"  # the league's LeagueInspection.OnMissing
    noun: str = "occasion"  # what the sport calls an occasion (``OccasionKind.noun``)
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
            f"{self.robot_name(r)} {r.reasons_for(self.noun)}" for r in self.cant_play
        )
        if self.blocked:
            return f"{self.team.name} cannot play: {parts}."
        if self.warns or not self.can_play:
            return f"{self.team.name}: {parts}."
        return f"{self.team.name}: {parts}; it may not play."


@dataclass(frozen=True)
class Request:
    """One question for the resolver: ``team`` on ``date``, at ``occasion`` when it has one.

    ``points`` are the inspection points asked (None: the league's active ones, read once per
    resolve); ``noun`` and ``names_single_robot`` are the sport's (``OccasionKind``).
    """

    key: object
    team: object
    profile: object
    date: datetime.date
    side: str = ""
    occasion: Occasion | None = None
    points: tuple | None = None
    noun: str = "occasion"
    names_single_robot: bool = False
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
    from inspection.models import InspectionCondition

    requests = _with_points(list(requests))
    profiled = [r for r in requests if r.profile is not None]
    histories, conditions = {}, {}
    if profiled:
        histories = robot_histories(
            {r.team.pk for r in profiled},
            max(r.date for r in profiled),
            occasions={r.occasion.key for r in profiled if _asks_for_its_own(r)},
            related=("checklist_version__checklist",),
        )
    open_ids = [i.pk for _, rows in histories.values() for i in rows if i.is_open_conditional]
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
            out[req.key] = TeamClearance(req.team, None, req.date, (), req.side)
            continue
        count = req.profile.robots_per_team
        out[req.key] = TeamClearance(
            req.team,
            req.mode,
            req.date,
            tuple(
                _robot_clearance(
                    req, number, *histories.get((req.team.pk, number), (None, ())), conditions
                )
                for number in range(1, count + 1)
            ),
            req.side,
            req.profile.on_missing,
            req.noun,
            count == 1 and req.names_single_robot,
        )
    return out


def _asks_for_its_own(req) -> bool:
    """Whether ``req`` asks for the inspection made for its very occasion."""
    from inspection.models import LeagueInspection

    return req.occasion is not None and req.mode == LeagueInspection.Mode.EVERY_GAME


def robot_histories(teams, upto, *, occasions=(), related=()) -> dict:
    """``{(team id, robot number): (robot, inspections)}`` for the robots of ``teams``: what
    ``judge_points`` reads. The inspections are those made up to the day ``upto`` or for one of
    ``occasions`` (keys), newest first, with ``occasion_start`` attached; ``related`` names what
    to load beside their point."""
    from inspection.models import Inspection, Robot

    by_robot = {}
    inspections = list(
        Inspection.objects.filter(
            Q(inspection_date__lte=upto) | Q(occasion__in=occasions), robot__team__in=teams
        )
        .select_related("point", *related)
        .order_by("robot_id", *NEWEST_FIRST)
    )
    attach_occasion_starts(inspections)
    for inspection in inspections:
        by_robot.setdefault(inspection.robot_id, []).append(inspection)
    return {
        (robot.team_id, robot.number): (robot, by_robot.get(robot.pk, []))
        for robot in Robot.objects.filter(team__in=teams)
    }


def attach_occasion_starts(inspections) -> None:
    """Set ``occasion_start`` on each of ``inspections``: when the occasion it was made for
    starts (None: no occasion or unscheduled)."""
    starts = occasion_starts({i.occasion for i in inspections if i.occasion})
    for inspection in inspections:
        inspection.occasion_start = starts.get(inspection.occasion)


def _counts_for(inspection, occasion: Occasion | None) -> bool:
    """Whether ``inspection`` can carry over to ``occasion``.

    A record made for an occasion later than this one (registered ahead of time) must not block
    an earlier one, even on the same day; one for this or an earlier occasion does. An Extra
    inspection counts for none.
    """
    if inspection.is_extra:
        return False
    if not inspection.occasion or occasion is None or inspection.occasion == occasion.key:
        return True
    start = inspection.occasion_start
    if start is None or occasion.starts_at is None:
        return False
    return start <= occasion.starts_at


def _latest_counting(history, date, occasion):
    """The newest of ``history`` made on or before ``date`` that counts for ``occasion``."""
    return next(
        (i for i in history if i.inspection_date <= date and _counts_for(i, occasion)), None
    )


@dataclass(frozen=True)
class Judgment:
    """What a robot still needs at one inspection point, and the record that says so."""

    need: Need | None
    record: object | None
    pregame_inspected: bool | None = None  # None unless the occasion's own record was asked for

    @property
    def status(self) -> str:
        """ "ok" | "conditional" | "failed" | "missing" | "pregame"."""
        return STATUS_OF_NEED[self.need]


def judge_points(
    points, history, date, occasion: Occasion | None = None, *, once_without_occasion=False
) -> list[Judgment]:
    """The one rule, asked by the gate and by the hub: what a robot with the inspections
    ``history`` (as ``robot_histories`` gives them) still needs at each of ``points`` on
    ``date``, for ``occasion``.

    An open Conditional blocks every point when it is the newest record that counts on ``date``.
    The occasion's own record is weighed with those even when it was made after ``date`` (a run
    left over from yesterday, inspected today): it replaces an older open Conditional.

    A "before each" point asks for the inspection made for ``occasion``; with none it asks for
    one all the same or, with ``once_without_occasion`` (the hub: nothing to come), counts the
    latest like "once"."""
    own = next((i for i in history if i.occasion == occasion.key), None) if occasion else None
    blocker = max(
        (i for i in (_latest_counting(history, date, occasion), own) if i is not None),
        key=recorded_key,
        default=None,
    )
    if blocker is not None and blocker.is_open_conditional:
        return [Judgment(Need.CONDITIONS, blocker)] * len(points)
    return [
        _judge_own(point, history, date, occasion, own)
        if point.moment == point.Moment.BEFORE_EACH and (occasion or not once_without_occasion)
        else _judge_latest(point, history, date, occasion)
        for point in points
    ]


def _judge_own(point, history, date, occasion, own) -> Judgment:
    """A "before each" ``point``: ``own``, the inspection made for ``occasion``, is asked for."""
    if own is None:
        latest = _latest_counting(_recorded_at(point, history), date, occasion)
        return Judgment(Need.PREGAME_INSPECTION, latest, False)
    return Judgment(Need.FAILED if own.result == own.Result.FAIL else None, own, True)


def _judge_latest(point, history, date, occasion) -> Judgment:
    """``point`` by the latest inspection recorded at it; a "daily" one needs it made on
    ``date``."""
    latest = _latest_counting(_recorded_at(point, history), date, occasion)
    daily = point.moment == point.Moment.DAILY
    if latest is None or (daily and latest.inspection_date < date):
        need = Need.INSPECTION_TODAY if daily else Need.INSPECTION
    else:
        need = Need.FAILED if latest.result == latest.Result.FAIL else None
    return Judgment(need, latest)


def _recorded_at(point, history) -> list:
    """Those of ``history`` that count for ``point``. One recorded at a "once" or "daily" point
    counts for that point only; one made for an occasion counts for the league's "before each"
    points (occasions have one flow, recorded at the first of them)."""
    if point.moment == point.Moment.BEFORE_EACH:
        return [i for i in history if i.occasion]
    return [i for i in history if not i.occasion and i.point_id == point.pk]


def _robot_clearance(req, number, robot, rows, conditions) -> RobotClearance:
    """One robot's clearance: its inspections judged once per active point of the league and
    the answers added up (a need of any point is a need of the robot; the status is the worst)."""
    own = req.occasion.key if _asks_for_its_own(req) else None
    history = [i for i in rows if i.inspection_date <= req.date or i.occasion == own]
    judgments = judge_points(req.points, history, req.date, req.occasion)
    shown = max(
        (j.record for j in judgments if j.record is not None), key=recorded_key, default=None
    )
    needs = tuple(dict.fromkeys(j.need for j in judgments if j.need is not None))
    return RobotClearance(
        number=number,
        robot_id=robot.pk if robot else None,
        name=robot.name if robot else "",
        inspection=shown,
        open_conditions=tuple(conditions.get(shown.pk, ())) if Need.CONDITIONS in needs else (),
        pregame_inspected=next(
            (j.pregame_inspected for j in judgments if j.pregame_inspected is not None), None
        ),
        needs=needs,
        status=worst_status(j.status for j in judgments),
        note=(shown.notes or "") if shown and shown.inspection_date == req.date else "",
    )


def day_clearances(teams, profile, date) -> dict:
    """``{team_id: TeamClearance}`` for ``teams`` of one league on ``date`` (no occasion).

    In every-game mode there is no occasion to look at: robots read "pregame" ("Inspection
    before each match") unless something else blocks them.
    """
    return occasion_clearances(Request(team.pk, team, profile, date) for team in teams)


def block_message(blocks) -> str:
    return " ".join(block.message for block in blocks)
