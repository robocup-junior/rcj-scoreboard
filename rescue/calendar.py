"""Rescue runs on the event calendar (#370). Read-only for now.

Decided 2026-10-29: runs are shown, never moved, from the calendar until the rescue field
model is settled (D-RES-03-1); every run links to the rescue run overview. Rescue fields
are their own lanes, a separate group beside soccer's tables. A run shows to a caller who
holds ``Cap.SCHEDULE_VIEW`` in its league.
"""

from __future__ import annotations

import datetime
from collections import defaultdict
from urllib.parse import urlencode

from django.urls import reverse

from core.calendar.rows import CalendarContext, CalItem, Lane, register
from core.numbering import natural_name_key
from rescue.models import RescueRun

# A run with no map still holds its field for a while.
MIN_RUN = datetime.timedelta(minutes=10)
DEFAULT_RUN = datetime.timedelta(minutes=8)


def run_length(run) -> datetime.timedelta:
    seconds = run.map.duration_seconds if run.map_id else None
    return max(MIN_RUN, datetime.timedelta(seconds=seconds) if seconds else DEFAULT_RUN)


class RescueCalendar:
    key = "rescue"

    def _runs(self, ctx: CalendarContext):
        if "rescue_runs" in ctx.cache:
            return ctx.cache["rescue_runs"]
        leagues = ctx.leagues_of("rescue")
        runs = []
        if leagues:
            first, _ = ctx.day_bounds(min(ctx.dates))
            _, last = ctx.day_bounds(max(ctx.dates))
            qs = (
                RescueRun.objects.filter(
                    stage__league__in=leagues,
                    start_time__isnull=False,
                    start_time__gte=first - datetime.timedelta(days=1),
                    start_time__lt=last,
                )
                .exclude(status=RescueRun.Status.CANCELLED)
                .select_related("stage__league", "team", "field", "map")
                .order_by("start_time", "pk")
            )
            if ctx.stage is not None:
                qs = qs.filter(stage=ctx.stage)
            runs = list(qs)
        ctx.cache["rescue_runs"] = runs
        return runs

    def lanes(self, ctx):
        if not ctx.leagues_of("rescue"):
            return []
        runs = self._runs(ctx)
        if ctx.view == "week":
            seen = {run.stage.league_id for run in runs}
            return [
                Lane(f"rescue-league:{league.pk}", league.abbrev, "Rescue")
                for league in ctx.leagues_of("rescue")
                if league.pk in seen
            ]
        fields = {run.field_id: run.field for run in runs}
        return [
            Lane(f"rescue:{field.pk}", field.name, "Rescue")
            for field in sorted(fields.values(), key=natural_name_key)
        ]

    def items(self, ctx):
        runs = self._runs(ctx)
        if not runs:
            return []
        if ctx.view == "week":
            return self._bands(ctx, runs)
        return [
            CalItem(
                kind="run",
                lane=f"rescue:{run.field_id}",
                start=run.start_time,
                end=run.start_time + run_length(run),
                label=run.team.name if run.team_id else "No team",
                detail=f"{run.stage.league.abbrev} · {run.stage.name}",
                url=self._stage_url(ctx, run.stage),
                state="done"
                if run.status in (run.Status.SCORED, run.Status.SIGNED)
                else "scheduled",
                source=self.key,
                obj_id=run.pk,
            )
            for run in runs
        ]

    def _stage_url(self, ctx, stage):
        return reverse(
            "rescue:stage_runs",
            kwargs={"slug": ctx.tournament.slug, "abbrev": stage.league.abbrev, "pk": stage.pk},
        )

    def _bands(self, ctx, runs):
        groups = defaultdict(list)
        for run in runs:
            groups[(run.stage.league_id, ctx.local(run.start_time).date())].append(run)
        items = []
        for (league_id, day), rows in sorted(groups.items(), key=lambda kv: (kv[0][1], kv[0][0])):
            if day not in ctx.dates:
                continue
            start = min(r.start_time for r in rows)
            end = max(r.start_time + run_length(r) for r in rows)
            league = rows[0].stage.league
            query = urlencode({"view": "day", "date": day.isoformat(), "league": league_id})
            items.append(
                CalItem(
                    kind="band",
                    lane=f"rescue-league:{league_id}",
                    start=start,
                    end=end,
                    label=f"{league.abbrev} · {len(rows)} run{'s' if len(rows) != 1 else ''}",
                    detail="",
                    url=reverse("tournament:calendar", kwargs={"slug": ctx.tournament.slug})
                    + f"?{query}",
                    state="scheduled",
                    source=self.key,
                    obj_id=league_id,
                )
            )
        return items


register(RescueCalendar())
