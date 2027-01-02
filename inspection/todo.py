"""The to-do items of a league whose robots are inspected, each read from the rows of the
Inspections tab (``inspection.status.rows``):

- how many robots still need the inspection before their next match or run ("before each");
- how many robots failed or have open conditions while their team plays within the hours of
  the setting;
- how many robots lack an inspection that is due once or each day while their team plays today.

``core.setup.todo`` calls this beside the sport's own provider, as it does for documents and
interviews.
"""

from __future__ import annotations

from datetime import datetime
from urllib.parse import urlencode

from django.urls import reverse

from core.models import League
from core.roles import Cap
from core.setup.todo import PHASE_STAGES, TodoContext, TodoItem
from core.setup.todo_rules import INSPECTION, TodoKind
from core.web.saved_filters import ONCE_PARAM
from inspection.models import InspectionPoint, LeagueInspection
from inspection.rules import NEED_TEXT, Need, worst_status
from inspection.sports import hooks_for
from inspection.status import Row, rows

#: The to-dos of this module with settings (``core.setup.todo_rules``).
KINDS: tuple[TodoKind, ...] = (
    TodoKind(
        "inspection_due",
        "Robots need an inspection before they play",
        INSPECTION,
        due="the next match or run",
    ),
    TodoKind(
        "inspection_blocked",
        "A robot failed the inspection or has open conditions, and its team plays soon",
        INSPECTION,
        before=240,
        lowest=30,
        highest=1440,
        unit="the team's next match or run",
    ),
    TodoKind(
        "inspection_today",
        "A robot lacks an inspection that is due, and its team plays today",
        INSPECTION,
        due="the team's next match or run",
    ),
)

#: The robot statuses of the Inspections tab that the "plays soon" item counts, in the gate's
#: words.
_BLOCKING = {
    "failed": NEED_TEXT[Need.FAILED],
    "conditional": NEED_TEXT[Need.CONDITIONS],
}
_NAMED = 3  # how many robots a hint names before "and N more"


def load(ctx: TodoContext) -> dict[int, list[Row]]:
    """``{league_id: [Row, ...]}``: the rows of the Inspections tab for the context's inspected
    leagues, judged in one call. Leagues that ignore a missing inspection are not judged: they
    ask for nothing. One query when no league is inspected."""
    on_missing = dict(
        InspectionPoint.objects.filter(
            league__in=ctx.leagues, active=True, league__inspection_setup__isnull=False
        )
        .values_list("league_id", "league__inspection_setup__on_missing")
        .distinct()
    )
    ignoring = {
        pk for pk, missing in on_missing.items() if missing == LeagueInspection.OnMissing.IGNORE
    }
    leagues = [lg for lg in ctx.leagues if lg.pk in on_missing and lg.pk not in ignoring]
    judged = rows(ctx.tournament, leagues, now=ctx.now) if leagues else []
    # Kept for the dashboard's ring, which shows these leagues too: every league but the
    # ignoring ones is settled (one without an inspection point has no rows).
    ctx.data["inspection_rows"] = {lg.pk for lg in ctx.leagues} - ignoring, judged
    out: dict[int, list[Row]] = {}
    for row in judged:
        out.setdefault(row.league.pk, []).append(row)
    ctx.data["inspection_match_day"] = _on_match_day(ctx, judged)
    return out


def _until(league: League, ctx: TodoContext) -> datetime:
    """The latest start of a match or run that counts as soon for ``inspection_blocked``."""
    return ctx.now + ctx.rules.before("inspection_blocked", league)


def _on_match_day(ctx: TodoContext, judged: list[Row]) -> dict[tuple[int, int], Row]:
    """``{(team id, point id): Row}`` for the teams whose match or run is soon and on a later
    date than today, judged on that date, as the warning on its page is. A run left open from
    an earlier day is still its team's next one and is judged on today: on its old date, a
    failure or a pass recorded since would not count. Read again only when there is such a
    team."""
    today = ctx.now.astimezone(ctx.tz).date()
    teams, leagues = set(), {}
    for row in judged:
        start = row.next_occasion.starts_at if row.next_occasion else None
        if (
            start is not None
            and start.astimezone(ctx.tz).date() > today
            and start <= _until(row.league, ctx)
        ):
            teams.add(row.team.pk)
            leagues[row.league.pk] = row.league
    if not teams:
        return {}
    again = rows(
        ctx.tournament, list(leagues.values()), now=ctx.now, team_ids=teams, on_occasion_day=True
    )
    return {(row.team.pk, row.point.pk): row for row in again}


def _hub_url(league: League, ctx: TodoContext) -> str:
    return (
        reverse("inspection:hub", kwargs={"slug": ctx.tournament.slug})
        + "?"
        # For this visit only: never saved over the hub's own filter.
        + urlencode({"sport": league.league_type, "league": league.pk, ONCE_PARAM: 1})
    )


def _robots(count: int, one: str, many: str) -> str:
    return f"1 robot {one}" if count == 1 else f"{count} robots {many}"


def _within(minutes: int) -> str:
    """ "4 hours", "1 hour", "90 minutes": the setting in words."""
    if minutes % 60:
        return f"{minutes} minutes"
    hours = minutes // 60
    return f"{hours} hour{'s' if hours != 1 else ''}"


def items(league: League, ctx: TodoContext) -> list[TodoItem]:
    found = ctx.data.get("inspection", {}).get(league.pk)
    if not found:
        return []
    return _due(league, found, ctx) + _blocked(league, found, ctx) + _today(league, found, ctx)


def _item(league: League, ctx: TodoContext, covers, *, step: str, **kwargs) -> TodoItem:
    return ctx.item(
        key=f"league:{league.pk}:{step}",
        league=league,
        stage=None,
        phase=PHASE_STAGES,
        url=_hub_url(league, ctx),
        cap=Cap.INSPECTION_RECORD,
        required=True,
        done=False,
        step=step,
        covers=tuple(
            f"league:{league.pk}:{step}:" + ":".join(map(str, cover)) for cover in sorted(covers)
        ),
        during_event=True,
        **kwargs,
    )


def _due(league: League, found: list[Row], ctx: TodoContext) -> list[TodoItem]:
    """Robots not yet inspected for their team's next match or run ("before each" points)."""
    found = [row for row in found if row.need]
    if not found:
        return []
    # One row per point: a robot under two "before each" points is waiting once, since one
    # inspection for the occasion counts for every such point.
    waiting = {
        (row.team.pk, cell.number, row.next_occasion.key)
        for row in found
        for cell in row.robots
        if cell.status == "missing"
    }
    starts = [row.next_occasion.starts_at for row in found if row.next_occasion.starts_at]
    noun = hooks_for(league.league_type).noun
    count = len(waiting)
    robots = "robot needs" if count == 1 else "robots need"
    return [
        _item(
            league,
            ctx,
            waiting,
            step="inspection_due",
            title=f"{count} {robots} an inspection before their next {noun}",
            hint=f"Inspect them on the Inspections tab, for their next {noun}.",
            due=min(starts, default=None),
        )
    ]


def _blocked(league: League, found: list[Row], ctx: TodoContext) -> list[TodoItem]:
    """Robots that failed or have open conditions (at any point) and whose team's next match or
    run starts within the setting, each judged on the date of that match or run."""
    until = _until(league, ctx)
    match_day = ctx.data.get("inspection_match_day", {})
    starts: dict[tuple, object] = {}
    statuses: dict[tuple, set] = {}
    names: dict[tuple, str] = {}
    for row in found:
        row = match_day.get((row.team.pk, row.point.pk), row)
        occasion = row.next_occasion
        if occasion is None or occasion.starts_at is None or occasion.starts_at > until:
            continue
        for cell in row.robots:
            if cell.status in _BLOCKING:
                robot = (row.team.pk, cell.number, occasion.key)
                starts[robot] = occasion.starts_at
                statuses.setdefault(robot, set()).add(cell.status)
                names[robot] = (
                    row.team.name if row.single_robot else (f"{row.team.name} robot {cell.number}")
                )
    if not starts:
        return []
    # Soonest first; a robot failed at one point and passed at another is named once.
    order = sorted(starts, key=lambda robot: (starts[robot], names[robot]))
    named = [f"{names[robot]} {_BLOCKING[worst_status(statuses[robot])]}" for robot in order]
    more = len(named) - _NAMED
    reasons = "; ".join(named[:_NAMED]) + (f"; and {more} more" if more > 0 else "")
    count = len(starts)
    return [
        _item(
            league,
            ctx,
            # With the status: a robot that fails after "open conditions" were dismissed is
            # listed again.
            [(*robot, worst_status(statuses[robot])) for robot in starts],
            step="inspection_blocked",
            title=_robots(
                count,
                "failed the inspection or has open conditions and plays",
                "failed the inspection or have open conditions and play",
            )
            + f" within {_within(int((until - ctx.now).total_seconds() // 60))}",
            hint=f"{reasons}. Inspect them again or clear the conditions on the Inspections tab.",
            due=min(starts.values()),
        )
    ]


def _today(league: League, found: list[Row], ctx: TodoContext) -> list[TodoItem]:
    """Robots without an inspection that is due once or each day, whose team's next match or
    run is today. One missing the inspection before each match or run is ``_due``'s."""
    today = ctx.now.astimezone(ctx.tz).date()
    lacking: dict[tuple, object] = {}
    points: dict[int, str] = {}
    for row in found:
        occasion = row.next_occasion
        if (
            row.point.moment == InspectionPoint.Moment.BEFORE_EACH
            or occasion is None
            or occasion.starts_at is None
            or occasion.starts_at.astimezone(ctx.tz).date() != today
        ):
            continue
        for cell in row.robots:
            if cell.due and cell.status == "missing":
                lacking[(row.team.pk, cell.number, row.point.pk, today.isoformat())] = (
                    occasion.starts_at
                )
                points[row.point.pk] = row.point.name
    if not lacking:
        return []
    count = len({(team, number) for team, number, _point, _day in lacking})
    return [
        _item(
            league,
            ctx,
            lacking,
            step="inspection_today",
            title=_robots(count, "plays", "play") + " today without the inspection that is due",
            hint=f"Due: {', '.join(points.values())}. Inspect them on the Inspections tab.",
            due=min(lacking.values()),
        )
    ]
