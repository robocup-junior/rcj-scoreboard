"""What the hub's Inspections tab shows: one row per team and inspection point of a league, the
point's status for each robot, the team's next occasion and whether something is due today.

A point's status for a robot is ``inspection.rules.judge_point``, the gate's own rule, asked in
the mode of the point's moment over the robot's inspections at that point (an occasion's record
counts for "before each" points). Per moment:

- ``once``: the robot's latest inspection at the point counts for the rest of the event.
- ``daily``: only an inspection of the day counts.
- ``before_each``: only the inspection recorded for the team's next occasion counts (or, with no
  occasion to come, the latest one).

An open Conditional on the latest inspection that counts is never passed, whatever came before:
it carries over until cleared or replaced by a newer inspection. A row's status is its worst
robot's. The sport's occasions come from ``inspection.sports`` hooks; a sport without hooks
has none.
"""

from __future__ import annotations

import datetime
from collections import defaultdict
from dataclasses import dataclass, field

from django.db.models import Count
from django.utils import timezone
from django.utils.translation import pgettext_lazy

from core.models import League, Team, tournament_tz
from inspection.models import Inspection, InspectionPoint, LeagueInspection, Robot
from inspection.nav import team_url
from inspection.rules import (
    Need,
    attach_occasion_starts,
    blocking_record,
    judge_point,
    need_text,
    worst_status,
)
from inspection.service import robots_per_team
from inspection.sports import Occasion, hooks_for, hooks_of_key

# The Status filter's values ("passed" is a robot status of "ok") and their words.
STATUSES = (
    ("passed", pgettext_lazy("inspection", "Passed")),
    ("conditional", pgettext_lazy("inspection", "Conditional")),
    ("failed", pgettext_lazy("inspection", "Failed")),
    ("missing", pgettext_lazy("inspection", "Missing")),
)
#: The words of a robot's marker and of a row's pill.
CELL_WORDS = {
    "ok": pgettext_lazy("inspection", "Ok"),
    "conditional": pgettext_lazy("inspection", "Conditional"),
    "failed": pgettext_lazy("inspection", "Failed"),
    "missing": pgettext_lazy("inspection", "Missing"),
}
ROW_WORDS = {
    "ok": pgettext_lazy("inspection", "passed"),
    "conditional": pgettext_lazy("inspection", "conditional"),
    "failed": pgettext_lazy("inspection", "failed"),
    "missing": pgettext_lazy("inspection", "missing"),
}
MARKERS = {"ok": "✔", "conditional": "!", "failed": "✕", "missing": "•"}


@dataclass(frozen=True)
class RobotCell:
    number: int
    status: str
    marker: str
    url: str
    due: bool = False  # has work an inspector can do on the row's day (``_is_due``)

    @property
    def words(self) -> str:
        return CELL_WORDS[self.status]


@dataclass
class Row:
    """One team at one inspection point: the point's status for each robot."""

    team: object
    league: League
    point: InspectionPoint
    single_robot: bool
    robots: list[RobotCell] = field(default_factory=list)
    next_occasion: Occasion | None = None
    due: bool = False  # not passed and due on the row's day
    need: str = ""  # "needs an inspection before this match": a robot not yet inspected for it

    @property
    def status(self) -> str:
        return worst_status(cell.status for cell in self.robots)

    @property
    def status_words(self) -> str:
        return ROW_WORDS[self.status]

    @property
    def inspect_url(self) -> str | None:
        """Where the first robot with work due goes, else the first not passed, else the first
        robot: its page, or the form for its next occasion (``_cell_url``)."""
        return next(
            (c.url for c in self.robots if c.due),
            next(
                (c.url for c in self.robots if c.status != "ok"),
                self.robots[0].url if self.robots else None,
            ),
        )

    @property
    def sort_key(self):
        start = self.next_occasion.starts_at if self.next_occasion else None
        return (
            start is None,
            start or datetime.datetime.max.replace(tzinfo=datetime.UTC),
            self.team.name.lower(),
            self.point.order,
            self.point.pk,
        )


def inspected_leagues(leagues) -> list[League]:
    """``leagues`` that have an active inspection point, in the order given."""
    live = set(
        InspectionPoint.objects.filter(
            league__in=leagues, active=True, league__inspection_setup__isnull=False
        ).values_list("league_id", flat=True)
    )
    return [league for league in leagues if league.pk in live]


def point_status(point, history, day, occasion) -> str:
    """The status of ``point`` for a robot whose inspections (newest first, with
    ``occasion_start`` attached) are ``history``: ``inspection.rules.judge_point``, the gate's
    own rule. "Before each" asks for the team's next ``occasion``; with none to come, the
    latest inspection counts as for "once". An open Conditional on ``rules.blocking_record``
    blocks every point."""
    key = occasion.key if occasion else ""
    start = occasion.starts_at if occasion else None
    recorded = next((i for i in history if i.occasion == key), None) if key else None
    blocking = blocking_record(history, day, key, start, recorded)
    judged = judge_point(
        point, history, day, key, start, blocking=blocking, once_without_occasion=True
    )
    return "missing" if judged.status == "pregame" else judged.status


def _is_due(point, status, day, judged_on, occasion, tz, inspects) -> bool:
    """Whether a robot with ``status`` at ``point`` has work an inspector can do on ``day``."""
    if status == "ok":
        return False
    if status == "conditional":  # its conditions can be met or cleared on ``day``
        return True
    if point.moment == InspectionPoint.Moment.BEFORE_EACH:
        start = occasion.starts_at if occasion else None
        if start is None:
            return False
        on = start.astimezone(tz).date()
        # An occasion left over from an earlier day and still open takes its record on ``day``.
        return on == day or (inspects and on < day)
    # A check made on ``day`` counts for a daily point on that day only, and for a once point
    # from that day on: none counts for an occasion chosen on an earlier day.
    if point.moment == InspectionPoint.Moment.DAILY:
        return judged_on == day
    return judged_on >= day


def _occasions(teams, hooks, day, today, now) -> dict:
    """``{team id: Occasion}``: the next one still to come (today) or the first of ``day``, for
    all ``teams`` of a league at once."""
    if hooks is None:
        return {}
    if day == today:
        return hooks.next_occasions(teams, now)
    return hooks.first_occasions_on(teams, day)


def _inspects_for(point, occasion, open_keys) -> bool:
    """Whether ``point`` inspects robots for ``occasion``: a "before each" point and an
    occasion that can still be played."""
    return (
        point.moment == InspectionPoint.Moment.BEFORE_EACH
        and occasion is not None
        and occasion.key in open_keys
    )


def _cell_url(tournament, team, number, occasion, asks) -> str:
    """Where a robot's marker goes: the form for ``occasion`` when it ``asks`` for one (not
    passed for it, a failed or open record included, for the inspection after the repair),
    else the robot's page."""
    if asks:
        return team_url(tournament.slug, team, number, new=1, occasion=occasion.key)
    return team_url(tournament.slug, team, number)


def rows(
    tournament, leagues, *, day=None, now=None, q="", team_ids=None, occasion_key=""
) -> list[Row]:
    """One ``Row`` per team and point of ``leagues`` (those with active points; others are
    skipped), for ``day`` (today by default), ordered by league, team name, then point.

    ``q`` (part of a team's name) and ``team_ids`` narrow the teams before anything else is
    read, so the cost follows the rows shown: a number of queries that grows with the sports, not
    with the leagues or teams. ``occasion_key`` (a match or run) keeps its teams and judges them for it
    in place of their next one, on its own local date (today when unscheduled) as the gate does.
    Filters on a row's status are ``select``'s."""
    now = now or timezone.now()
    tz = tournament_tz(tournament)
    today = now.astimezone(tz).date()
    day = day or today
    chosen = None
    judged_on = upto = day
    if occasion_key:
        hooks = hooks_of_key(occasion_key)
        chosen = hooks.occasion_teams(occasion_key) if hooks is not None else None
        if chosen is None:
            return []
        team_ids = set(chosen[1]) if team_ids is None else set(chosen[1]) & set(team_ids)
        start = chosen[0].starts_at
        judged_on = start.astimezone(tz).date() if start else today
        # Its own record can be made after its day, up to today.
        upto = max(judged_on, today)
    out = []
    leagues = inspected_leagues(leagues)
    # Read for every league at once, so the query count does not grow with the leagues.
    setups = {s.league_id: s for s in LeagueInspection.objects.filter(league__in=leagues)}
    points_of = defaultdict(list)
    for point in InspectionPoint.objects.filter(league__in=leagues, active=True).order_by(
        "order", "pk"
    ):
        points_of[point.league_id].append(point)
    found = Team.objects.filter(league__in=leagues).order_by("name")
    if q:
        found = found.filter(name__icontains=q)
    if team_ids is not None:
        found = found.filter(pk__in=team_ids)
    by_pk = {league.pk: league for league in leagues}
    teams_of = defaultdict(list)
    for team in found:
        team.league = by_pk[team.league_id]
        teams_of[team.league_id].append(team)
    every_team = [team for listed in teams_of.values() for team in listed]
    if not every_team:
        return out
    robots = {(r.team_id, r.number): r for r in Robot.objects.filter(team__in=every_team)}
    inspections = list(
        Inspection.objects.filter(robot__team__in=every_team, inspection_date__lte=upto)
        .select_related("point")
        .order_by("robot_id", "-inspection_date", "-pk")
    )
    sports = {league.league_type for league in leagues if teams_of[league.pk]}
    attach_occasion_starts(inspections, sports)
    history = defaultdict(list)
    for inspection in inspections:
        history[inspection.robot_id].append(inspection)
    occasions, open_keys = {}, set()
    for sport in sports:
        hooks = hooks_for(sport)
        teams = [t for t in every_team if by_pk[t.league_id].league_type == sport]
        if chosen is not None:
            found_occasions = {team.pk: chosen[0] for team in teams}
        else:
            found_occasions = _occasions(teams, hooks, day, today, now)
        occasions |= found_occasions
        # A played match or run (an earlier day, a chosen one) is no longer inspected for.
        if hooks:
            open_keys |= hooks.open_keys(o.key for o in found_occasions.values())
    for league in leagues:
        teams = teams_of[league.pk]
        if not teams:
            continue
        points = points_of[league.pk]
        hooks = hooks_for(league.league_type)
        need = need_text(Need.PREGAME_INSPECTION, hooks.noun) if hooks else ""
        count = robots_per_team(setups[league.pk])
        for team in teams:
            occasion = occasions.get(team.pk)
            shown = occasion.dated(day, tz) if occasion else None
            statuses = {p.pk: [] for p in points}
            for number in range(1, count + 1):
                robot = robots.get((team.pk, number))
                inspections = history.get(robot.pk, []) if robot else []
                for point in points:
                    statuses[point.pk].append(point_status(point, inspections, judged_on, occasion))
            for point in points:
                inspects = _inspects_for(point, occasion, open_keys)
                cells = [
                    RobotCell(
                        number,
                        status,
                        MARKERS[status],
                        _cell_url(tournament, team, number, occasion, inspects and status != "ok"),
                        _is_due(point, status, day, judged_on, occasion, tz, inspects),
                    )
                    for number, status in enumerate(statuses[point.pk], start=1)
                ]
                row = Row(team, league, point, count == 1, cells, shown)
                # Any robot with work to do, not the worst status: an open Conditional stays
                # due beside a robot whose missing check cannot count for this occasion.
                row.due = any(cell.due for cell in cells)
                # Open conditions or a failure are the robot's own status, as at the gate.
                if inspects and any(cell.status == "missing" for cell in cells):
                    row.need = need
                out.append(row)
    return out


def row_count(leagues) -> int:
    """How many rows ``rows`` makes for ``leagues`` without any filter: teams times active
    points per league, from two grouped counts."""
    leagues = inspected_leagues(leagues)
    points = dict(
        InspectionPoint.objects.filter(league__in=leagues, active=True)
        .values("league")
        .annotate(n=Count("pk"))
        .values_list("league", "n")
    )
    teams = dict(
        Team.objects.filter(league__in=leagues)
        .values("league")
        .annotate(n=Count("pk"))
        .values_list("league", "n")
    )
    return sum(n * teams.get(league_id, 0) for league_id, n in points.items())


def select(all_rows, *, status="", due=False) -> list[Row]:
    """``all_rows`` narrowed by status or "due"; due rows are sorted by next occasion then team
    name, the rest keep their order."""
    out = [
        row
        for row in all_rows
        if (not status or row.status == ("ok" if status == "passed" else status))
        and (not due or row.due)
    ]
    return sorted(out, key=lambda row: row.sort_key) if due else out
