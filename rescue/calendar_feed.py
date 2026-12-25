"""Rescue's runs on the calendar: rescue's ``Provider`` of ``core.calendar.feed``.

A run with a start shows to a caller who holds ``Cap.SCHEDULE_VIEW`` in its league, on its
rescue field, opening its run page (``rescue.run_page``). A caller with ``Cap.SCHEDULE_EDIT`` in
the league drags them (``rescue.calendar_moves``) while the tournament is not archived; to that
caller a run with no start waits in the tray.
"""

from __future__ import annotations

from core.calendar.entries import IN_THE_TRAY, ScheduleEntry
from core.calendar.feed import FeedContext
from core.ical.export import ExportItem
from core.models import Stage
from core.people import service as people
from core.roles import Cap
from rescue.models import RescueRun
from rescue.publishing import published_runs
from rescue.rules.service import time_limits

#: What an entry reads of a run.
_RELATED = ("stage__league", "team", "field", "round")


def _what(run) -> str:
    """``#3 · X: Team (IR, Round 1)``: the run in a calendar feed."""
    where = ", ".join([run.stage.league.abbrev, *([run.round.name] if run.round_id else [])])
    return f"#{run.reference}: {run.team.name if run.team_id else 'Rescue run'} ({where})"


def entries(runs) -> list[ScheduleEntry]:
    """The ``runs`` (a list) as schedule entries, in their order. Never with a score: Rescue shows
    it only for rounds the committee published."""
    limits = time_limits({run.stage_id for run in runs})
    return [
        ScheduleEntry(
            kind="run",
            pk=run.pk,
            code=f"#{run.reference}" + (f" · {run.round.name}" if run.round_id else ""),
            title=f"Rescue run {run.reference}",
            summary=f"Rescue run {_what(run)}",
            stage=run.stage,
            group_key=f"run-s{run.stage_id}",
            group=f"{run.stage.league.abbrev} {run.stage.name}",
            round=run.round.name if run.round_id else "",
            home=run.team.name if run.team_id else "No team",
            away="",
            home_team_id=run.team_id,
            away_team_id=None,
            start=run.start_time,
            length=run.length_with(limits[run.stage_id]),
            field=run.field,
            done=run.status in RescueRun.FINISHED_STATUSES,
        )
        for run in runs
    ]


class RescueFeed:
    @staticmethod
    def published(leagues, team):
        runs = published_runs(RescueRun.objects.select_related(*_RELATED))
        if team is None:
            return entries(list(runs.filter(stage__league__in=leagues)))
        return entries(list(runs.filter(team=team, stage__league=team.league)))

    @staticmethod
    def seats(referee):
        """The runs the referee's account judges."""
        if not referee.person.user_id:
            return []
        runs = list(
            published_runs(RescueRun.objects.select_related(*_RELATED))
            .filter(
                stage__league__tournament=referee.tournament_id,
                people__user_id=referee.person.user_id,
                start_time__isnull=False,
            )
            .distinct()
        )
        return [
            ExportItem.of(row, f"Judge {_what(run)}", "Run")
            for run, row in zip(runs, entries(runs), strict=True)
        ]

    def items(self, ctx: FeedContext) -> list[dict]:
        leagues = [lg for lg in ctx.visible_leagues if lg.league_type == "rescue"]
        if not leagues:
            return []
        edit = {lg.pk: Cap.SCHEDULE_EDIT in ctx.staff.caps(lg) for lg in leagues}
        locked = ctx.tournament.is_archived
        runs = list(
            RescueRun.objects.filter(stage__league__in=leagues)
            .select_related(*_RELATED)
            .order_by("start_time", "pk")
        )
        runs = [r for r in runs if r.start_time is not None or edit[r.stage.league_id]]
        seated = people.run_people(ctx.tournament, [r.pk for r in runs]) if ctx.people_ok else {}
        out = []
        for run, shown in zip(runs, entries(runs), strict=True):
            item = {
                **shown.card(),
                "pending": False,
                "draft": run.stage.status == Stage.Status.DRAFT,
                "version": run.version,
                "token": run.version,
                "done": shown.done,
                "edit": edit[run.stage.league_id] and not locked,
                "url": ctx.url(
                    "rescue:stage_run",
                    abbrev=run.stage.league.abbrev,
                    pk=run.stage_id,
                    run_pk=run.pk,
                ),
                "dur": shown.minutes,
                "people": ctx.people(people.RUN_NEEDS, seated.get(run.pk, [])),
            }
            out.append({**item, **(shown.slot(ctx) if shown.start else IN_THE_TRAY)})
        return out
