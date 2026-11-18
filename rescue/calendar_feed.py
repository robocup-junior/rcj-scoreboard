"""Rescue's runs on the calendar (#553): the ``"run"`` provider of ``core.calendar_feed``.

A run with a start shows to a caller who holds ``Cap.SCHEDULE_VIEW`` in its league, on its
rescue field, linking to its stage's runs. Runs are movable (user decision 2026-11-18, replacing
D-RES-03-1): a caller with ``Cap.SCHEDULE_EDIT`` in the league drags them (``rescue.calendar_moves``)
while the tournament is not archived; to that caller a run with no start waits in the tray.
"""

from __future__ import annotations

import datetime

from core import people
from core.calendar_feed import FeedContext, minutes, register
from core.roles import Cap
from rescue.models import RescueRun

# A run with no round and no map still holds its field for a while.
MIN_RUN = datetime.timedelta(minutes=10)
DEFAULT_RUN = datetime.timedelta(minutes=8)


def run_length(run) -> datetime.timedelta:
    """How long a run holds its field, team and judge: its round's slot ("Run length" on the
    round form); a run with no round falls back to its map's duration (at least ``MIN_RUN``).
    The calendar card and the move checks (``rescue.calendar_moves``) both use this."""
    if run.round_id is not None:
        return datetime.timedelta(minutes=run.round.slot_minutes)
    seconds = run.map.duration_seconds if run.map_id else None
    return max(MIN_RUN, datetime.timedelta(seconds=seconds) if seconds else DEFAULT_RUN)


class RescueFeed:
    key = "run"

    def items(self, ctx: FeedContext) -> list[dict]:
        leagues = [lg for lg in ctx.visible_leagues if lg.league_type == "rescue"]
        if not leagues:
            return []
        edit = {lg.pk: Cap.SCHEDULE_EDIT in ctx.staff.caps(lg) for lg in leagues}
        locked = ctx.tournament.is_archived
        runs = list(
            RescueRun.objects.filter(stage__league__in=leagues)
            .exclude(status=RescueRun.Status.CANCELLED)
            .select_related("stage__league", "team", "field", "map", "round")
            .order_by("start_time", "pk")
        )
        runs = [r for r in runs if r.start_time is not None or edit[r.stage.league_id]]
        seated = people.run_people(ctx.tournament, [r.pk for r in runs]) if ctx.people_ok else {}
        out = []
        for run in runs:
            item = {
                "id": run.pk,
                "kind": "run",
                "code": f"Run {run.pk}",
                "league": run.stage.league_id,
                "stage": run.stage_id,
                "stageName": run.stage.name,
                "group": f"{run.stage.league.abbrev} {run.stage.name}",
                "groupKey": f"run-s{run.stage_id}",
                "home": run.team.name if run.team_id else "No team",
                "away": "",
                "homeTeam": run.team_id,
                "awayTeam": None,
                "pending": False,
                "version": run.version,
                "token": run.version,
                "done": run.status in (run.Status.SCORED, run.Status.SIGNED),
                "edit": edit[run.stage.league_id] and not locked,
                "url": ctx.url(
                    "rescue:stage_runs", abbrev=run.stage.league.abbrev, pk=run.stage_id
                ),
                "dur": int(run_length(run).total_seconds() // 60),
                "people": ctx.people(people.RUN_NEEDS, seated.get(run.pk, [])),
            }
            if run.start_time is None:
                out.append({**item, "day": None, "start": None, "table": None})
                continue
            start = ctx.local(run.start_time)
            out.append(
                {
                    **item,
                    "day": start.date().isoformat(),
                    "start": minutes(start),
                    "table": run.field_id,
                }
            )
        return out


register(RescueFeed())
