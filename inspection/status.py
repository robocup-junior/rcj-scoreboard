"""What the hub's Inspections tab shows: one row per team of a league with inspection points,
the status of each point, the team's next occasion and whether something is due today.

A point's status for a robot is ``inspection.rules.judge``, the gate's own rule, asked in the
mode of the point's moment over the robot's inspections of the point's kind (an occasion's
record counts for "before each" points, any other for the rest). Per moment:

- ``once``: the robot's latest inspection counts for the rest of the event.
- ``daily``: only an inspection of the day counts.
- ``before_each``: only the inspection recorded for the team's next occasion counts (or, with no
  occasion to come, the latest one).

An open Conditional on the latest inspection that counts is never passed, whatever came before:
it carries over until cleared or replaced by a newer inspection. A team's status is its worst
robot's. The sport's occasions come from ``inspection.sports`` hooks; a sport without hooks
has none.
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass, field

from django.utils import timezone

from core.models import League, tournament_tz
from inspection.models import Inspection, InspectionPoint, LeagueInspection, Robot
from inspection.nav import team_url
from inspection.rules import attach_occasion_starts, judge, latest_counting, worst_status
from inspection.service import robots_per_team
from inspection.sports import Occasion, hooks_for

# The Status filter's values ("passed" is a robot status of "ok") and their words.
STATUSES = (
    ("passed", "Passed"),
    ("conditional", "Conditional"),
    ("failed", "Failed"),
    ("missing", "Missing"),
)
MARKERS = {"ok": "✔", "conditional": "!", "failed": "✕", "missing": "•"}


@dataclass(frozen=True)
class RobotCell:
    number: int
    status: str
    marker: str
    url: str


@dataclass(frozen=True)
class PointCell:
    point: InspectionPoint
    status: str
    due: bool  # not passed and due on the row's day


@dataclass
class Row:
    team: object
    league: League
    single_robot: bool
    robots: list[RobotCell] = field(default_factory=list)
    points: list[PointCell] = field(default_factory=list)
    next_occasion: Occasion | None = None

    @property
    def status(self) -> str:
        return worst_status(cell.status for cell in self.robots)

    @property
    def inspect_url(self) -> str | None:
        """The page of the first robot not passed (else the first robot)."""
        return next(
            (c.url for c in self.robots if c.status != "ok"),
            self.robots[0].url if self.robots else None,
        )

    @property
    def due(self) -> bool:
        return any(cell.due for cell in self.points)

    @property
    def sort_key(self):
        start = self.next_occasion.starts_at if self.next_occasion else None
        return (
            start is None,
            start or datetime.datetime.max.replace(tzinfo=datetime.UTC),
            self.team.name.lower(),
        )


def inspected_leagues(leagues) -> list[League]:
    """``leagues`` that have an active inspection point, in the order given."""
    live = set(
        InspectionPoint.objects.filter(
            league__in=leagues, active=True, league__inspection_setup__isnull=False
        ).values_list("league_id", flat=True)
    )
    return [league for league in leagues if league.pk in live]


def _belongs(inspection, point) -> bool:
    """An inspection counts for every point of its kind, like the gate: one made for an
    occasion for "before each", any other (one a day) for the rest."""
    return bool(inspection.occasion) == (point.moment == InspectionPoint.Moment.BEFORE_EACH)


_MODES = {
    InspectionPoint.Moment.ONCE: LeagueInspection.Mode.ONCE,
    InspectionPoint.Moment.DAILY: LeagueInspection.Mode.DAILY,
    InspectionPoint.Moment.BEFORE_EACH: LeagueInspection.Mode.EVERY_GAME,
}


def point_status(point, history, day, occasion) -> str:
    """The status of ``point`` for a robot whose inspections (newest first, with
    ``occasion_start`` attached) are ``history``: ``inspection.rules.judge`` asked in the mode
    of the point's moment, over the inspections of the point's kind. "Before each" asks for
    the team's next ``occasion``; with none to come, the latest inspection counts as for
    "once". An open Conditional on the latest inspection that counts blocks every point."""
    key = occasion.key if occasion else ""
    start = occasion.starts_at if occasion else None
    mine = [i for i in history if _belongs(i, point)]
    mode, recorded = _MODES[point.moment], None
    if point.moment == InspectionPoint.Moment.BEFORE_EACH:
        if occasion is None:
            mode = LeagueInspection.Mode.ONCE
        else:
            recorded = next((i for i in mine if i.occasion == key), None)
    blocking = latest_counting(history, day, key, start)
    status = judge(mode, mine, day, key, start, recorded, blocking).status
    return "missing" if status == "pregame" else status


def _is_due(point, status, day, occasion, tz) -> bool:
    if status == "ok":
        return False
    if point.moment != InspectionPoint.Moment.BEFORE_EACH:
        return True
    start = occasion.starts_at if occasion else None
    return start is not None and start.astimezone(tz).date() == day


def _occasion(team, hooks, day, today, now):
    if hooks is None or not hooks.has_before_each:
        return None
    if day == today:
        return hooks.next_occasion(team, now)
    return next(iter(hooks.occasions_today(team, day)), None)


def rows(tournament, leagues, *, day=None, now=None) -> list[Row]:
    """One ``Row`` per team of ``leagues`` (those with active points; others are skipped), for
    ``day`` (today by default), ordered by league then team name."""
    now = now or timezone.now()
    tz = tournament_tz(tournament)
    today = now.astimezone(tz).date()
    day = day or today
    out = []
    for league in inspected_leagues(leagues):
        setup = LeagueInspection.objects.get(league=league)
        points = list(InspectionPoint.objects.filter(league=league, active=True))
        teams = list(league.teams.order_by("name"))
        robots = {(r.team_id, r.number): r for r in Robot.objects.filter(team__in=teams)}
        history = {}
        inspections = list(
            Inspection.objects.filter(robot__team__in=teams, inspection_date__lte=day).order_by(
                "robot_id", "-inspection_date", "-pk"
            )
        )
        attach_occasion_starts(inspections, {league.league_type})
        for inspection in inspections:
            history.setdefault(inspection.robot_id, []).append(inspection)
        hooks = hooks_for(league.league_type)
        count = robots_per_team(setup)
        for team in teams:
            occasion = _occasion(team, hooks, day, today, now)
            row = Row(team, league, single_robot=count == 1, next_occasion=occasion)
            by_point = {p.pk: [] for p in points}
            for number in range(1, count + 1):
                robot = robots.get((team.pk, number))
                inspections = history.get(robot.pk, []) if robot else []
                statuses = []
                for point in points:
                    status = point_status(point, inspections, day, occasion)
                    by_point[point.pk].append(status)
                    statuses.append(status)
                worst = worst_status(statuses)
                row.robots.append(
                    RobotCell(
                        number, worst, MARKERS[worst], team_url(tournament.slug, team, number)
                    )
                )
            for point in points:
                status = worst_status(by_point[point.pk])
                row.points.append(
                    PointCell(point, status, _is_due(point, status, day, occasion, tz))
                )
            out.append(row)
    return out


def due_today(tournament, sports, now=None) -> list[Row]:
    """The rows of ``sports`` with a point due today and not passed, by next occasion (the
    soonest first, none last), then team name."""
    leagues = League.objects.filter(tournament=tournament, league_type__in=sports).order_by(
        "order", "name"
    )
    return select(rows(tournament, list(leagues), now=now), due=True)


def select(all_rows, *, q="", leagues=None, status="", due=False) -> list[Row]:
    """``all_rows`` narrowed by team name, leagues, status or "due"; due rows are sorted by next
    occasion then team name, the rest keep their order."""
    out = [
        row
        for row in all_rows
        if (not q or q.lower() in row.team.name.lower())
        and (not leagues or row.league in leagues)
        and (not status or row.status == ("ok" if status == "passed" else status))
        and (not due or row.due)
    ]
    return sorted(out, key=lambda row: row.sort_key) if due else out
