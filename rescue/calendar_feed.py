"""Rescue's runs on the calendar (#553): the ``"run"`` provider of ``core.calendar.feed``.

A run with a start shows to a caller who holds ``Cap.SCHEDULE_VIEW`` in its league, on its
rescue field, opening its run page (``rescue.run_page``). Runs are movable (user decision
2026-11-18, replacing D-RES-03-1): a caller with ``Cap.SCHEDULE_EDIT`` in the league drags them
(``rescue.calendar_moves``) while the tournament is not archived; to that caller a run with no
start waits in the tray.
"""

from __future__ import annotations

from django.utils.translation import gettext

from core.calendar.feed import FeedContext, minutes, register
from core.models import Stage
from core.people import seats as people
from core.roles import Cap
from rescue.models import RescueRun
from rescue.rules.service import time_limits


class RescueFeed:
    key = "run"

    @staticmethod
    def ical(request):
        """The feed's runs (``core.ical.providers``). A league or whole-tournament feed carries
        the placed runs of its rescue leagues as the public sees them (no draft stage), with the team and the field; a referee feed the runs the referee's
        account judges, and scope "user" the same for an account. A team's runs come with its
        schedule (``core.ical.team``)."""
        from core.ical.export import ExportItem

        judge = None
        if request.scope == "referee" and request.referee:
            judge = request.referee.person.user_id
        elif request.scope == "user" and request.user:
            judge = request.user.pk
        if request.scope in ("event", "league"):
            runs = RescueRun.objects.filter(
                stage__league__in=[lg for lg in request.leagues if lg.league_type == "rescue"]
            ).exclude(stage__status=Stage.Status.DRAFT)
            text = gettext("Rescue run #%(number)s: %(team)s (%(where)s)")
        elif judge:
            runs = (
                RescueRun.objects.filter(
                    stage__league__tournament=request.tournament,
                    people__user_id=judge,
                )
                .exclude(stage__status=Stage.Status.DRAFT)
                .distinct()
            )
            text = gettext("Judge #%(number)s: %(team)s (%(where)s)")
        else:
            return []
        runs = list(
            runs.filter(start_time__isnull=False).select_related(
                "stage__league", "team", "field", "map", "round"
            )
        )
        limits = time_limits({r.stage_id for r in runs})
        return [
            ExportItem(
                key=f"run-{run.pk}",
                summary=text
                % {
                    "number": run.reference,
                    "team": run.team.name if run.team_id else gettext("Rescue run"),
                    "where": run.stage.league.abbrev
                    + (f", {run.round.name}" if run.round_id else ""),
                },
                starts_at=run.start_time,
                ends_at=run.start_time + run.length_with(limits[run.stage_id]),
                location=run.field.name,
                categories=(run.stage.league.abbrev, gettext("Run")),
                finished=run.status in RescueRun.FINISHED_STATUSES,
            )
            for run in runs
        ]

    def items(self, ctx: FeedContext) -> list[dict]:
        leagues = [lg for lg in ctx.visible_leagues if lg.league_type == "rescue"]
        if not leagues:
            return []
        edit = {lg.pk: Cap.SCHEDULE_EDIT in ctx.staff.caps(lg) for lg in leagues}
        locked = ctx.tournament.is_archived
        runs = list(
            RescueRun.objects.filter(stage__league__in=leagues)
            .select_related("stage__league", "team", "field", "map", "round")
            .order_by("start_time", "pk")
        )
        runs = [r for r in runs if r.start_time is not None or edit[r.stage.league_id]]
        seated = people.run_people(ctx.tournament, [r.pk for r in runs]) if ctx.people_ok else {}
        limits = time_limits({r.stage_id for r in runs})
        out = []
        for run in runs:
            item = {
                "id": run.pk,
                "kind": "run",
                "code": f"#{run.reference}" + (f" · {run.round.name}" if run.round_id else ""),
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
                "draft": run.stage.status == Stage.Status.DRAFT,
                "version": run.version,
                "token": run.version,
                "done": run.status in RescueRun.FINISHED_STATUSES,
                "edit": edit[run.stage.league_id] and not locked,
                "url": ctx.url(
                    "rescue:stage_run",
                    abbrev=run.stage.league.abbrev,
                    pk=run.stage_id,
                    run_pk=run.pk,
                ),
                "dur": int(run.length_with(limits[run.stage_id]).total_seconds() // 60),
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
