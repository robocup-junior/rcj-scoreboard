"""Rescue's runs on the calendar (#553): the ``"run"`` provider of ``core.calendar_feed``.

A run with a start shows to a caller who holds ``Cap.SCHEDULE_VIEW`` in its league, on its
rescue field, linking to its stage's runs. Runs are shown, not moved (D-RES-03-1).
"""

from __future__ import annotations

import datetime

from core import people
from core.calendar_feed import FeedContext, minutes, register
from rescue.models import RescueRun

# A run with no map still holds its field for a while.
MIN_RUN = datetime.timedelta(minutes=10)
DEFAULT_RUN = datetime.timedelta(minutes=8)


def run_length(run) -> datetime.timedelta:
    seconds = run.map.duration_seconds if run.map_id else None
    return max(MIN_RUN, datetime.timedelta(seconds=seconds) if seconds else DEFAULT_RUN)


class RescueFeed:
    key = "run"

    def items(self, ctx: FeedContext) -> list[dict]:
        leagues = [lg for lg in ctx.visible_leagues if lg.league_type == "rescue"]
        if not leagues:
            return []
        runs = list(
            RescueRun.objects.filter(stage__league__in=leagues, start_time__isnull=False)
            .exclude(status=RescueRun.Status.CANCELLED)
            .select_related("stage__league", "team", "field", "map")
            .order_by("start_time", "pk")
        )
        seated = people.run_people(ctx.tournament, [r.pk for r in runs]) if ctx.people_ok else {}
        out = []
        for run in runs:
            start = ctx.local(run.start_time)
            out.append(
                {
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
                    "version": 0,
                    "token": None,
                    "done": run.status in (run.Status.SCORED, run.Status.SIGNED),
                    "edit": False,  # runs are shown, never moved (D-RES-03-1)
                    "url": ctx.url(
                        "rescue:stage_runs", abbrev=run.stage.league.abbrev, pk=run.stage_id
                    ),
                    "dur": int(run_length(run).total_seconds() // 60),
                    "people": ctx.people(people.RUN_NEEDS, seated.get(run.pk, [])),
                    "day": start.date().isoformat(),
                    "start": minutes(start),
                    "table": run.field_id,
                }
            )
        return out


register(RescueFeed())
