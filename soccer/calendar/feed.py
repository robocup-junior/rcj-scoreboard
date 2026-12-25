"""Soccer's matches on the calendar: soccer's ``Provider`` of ``core.calendar.feed``.

A match shows to a caller who holds ``Cap.SCHEDULE_VIEW`` in its league; an internal one only to
those who edit that league's schedule (``soccer.publish.snapshot``). A scheduled match without a time
or without a field waits in the tray (no ``day``), and so does a played match without a time. The
tournament's schedule settings give every league's grid (``grid``).
"""

from __future__ import annotations

from core.calendar.entries import IN_THE_TRAY
from core.calendar.feed import FeedContext, minutes
from core.models import League, Stage
from core.people import service as people
from core.roles import Cap
from soccer.calendar import entries
from soccer.fixtures.labels import humanize_placeholder
from soccer.importance import choice_of as importance_choice
from soccer.models import Match
from soccer.publish.snapshot import only_what_the_caller_may_see
from soccer.schedule.problems import outside_hours
from soccer.schedule.timing import (
    league_grid_anchor,
    league_slot,
    referees_needed_by_stage,
)


def _side(match, side: str) -> str:
    """The team's name, else its readable placeholder ("Winner SF1"), else "To be decided"."""
    team = match.home_team if side == "home" else match.away_team
    if team is not None:
        return team.name
    placeholder = getattr(match, f"{side}_placeholder")
    return humanize_placeholder(placeholder) if placeholder else "To be decided"


class SoccerFeed:
    #: The tournament's schedule settings (kept here) set the slot and anchor of every league,
    #: whatever its sport: calendar items snap to the selected league's grid.
    grid_league_types = tuple(League.Type.values)

    published = staticmethod(entries.published)
    planned = staticmethod(entries.planned_rounds)
    seats = staticmethod(entries.seats)

    def grid(self, league, opens) -> dict:
        anchors = {}
        for day, starts in opens.items():
            anchor = league_grid_anchor(league, starts)
            if anchor is not None:
                anchors[day] = minutes(anchor)
        return {
            "slot": max(1, int(league_slot(league).total_seconds() // 60)),
            "anchors": anchors,
        }

    def stages(self, ctx: FeedContext) -> list[dict]:
        """The soccer stages of the leagues whose schedule the caller edits (the Shift dialog
        shifts matches of one of them)."""
        leagues = [
            lg
            for lg in ctx.visible_leagues
            if lg.league_type == League.Type.SOCCER and Cap.SCHEDULE_EDIT in ctx.staff.caps(lg)
        ]
        if not leagues:
            return []
        return [
            {"id": stage.pk, "name": stage.name, "league": stage.league_id}
            for stage in Stage.objects.filter(league__in=leagues).select_related("league")
        ]

    def items(self, ctx: FeedContext) -> list[dict]:
        rows = (
            Match.objects.filter(stage__league__in=ctx.visible_leagues, is_bye=False)
            .holding_a_slot()
            .with_timing()
            .select_related("stage_round", "field", "home_team", "away_team")
            .prefetch_related("match_referees__referee__person")
            .order_by("scheduled_start", "pk")
        )
        # Internal matches only for those who can edit that league's schedule.
        rows = list(only_what_the_caller_may_see(rows, ctx.staff, ctx.visible_leagues))
        out = []
        edit = {lg.pk: Cap.SCHEDULE_EDIT in ctx.staff.caps(lg) for lg in ctx.visible_leagues}
        # Schedule automatically also picks the referees (``resolve_match``).
        auto = {lg.pk: Cap.REFEREES_MANAGE in ctx.staff.caps(lg) for lg in ctx.visible_leagues}
        locked = ctx.tournament.is_archived
        referees_needed = referees_needed_by_stage({match.stage for match in rows})
        # A match in closed hours is outlined red for those who can move it.
        closed = (
            {}
            if locked
            else dict(outside_hours(ctx.tournament, [m for m in rows if edit[m.stage.league_id]]))
        )
        for match in rows:
            league = match.stage.league
            shown = entries.entry(match)
            item = {
                **shown.card(),
                "home": _side(match, "home"),
                "away": _side(match, "away"),
                "pending": match.is_pairing_pending,
                # internal / published / changed: the publish state (Match.publish_state).
                "pub": match.publish_state,
                "version": match.version,
                "token": match.version,
                "done": shown.done,
                "edit": edit[league.pk] and not locked and match.is_reschedulable,
                # The match panel (calendar_app.js): its Important value, "" while worked out.
                "importance": importance_choice(match.importance_override)
                if edit[league.pk]
                else None,
                "auto": edit[league.pk]
                and auto[league.pk]
                and not locked
                and match.status == Match.Status.SCHEDULED,
                # Scheduled on this calendar (its panel): no page of its own to open.
                "url": None,
                "dur": shown.minutes,
                # A stored length: the panel's Length box shows it (empty: the league's slot,
                # which follows a later change of the slot). A new match stores the slot of its
                # day, so the box shows that too and can clear it.
                "ownLength": match.duration is not None,
                "people": ctx.people(
                    people.match_needs(referees_needed[match.stage_id]),
                    [
                        (
                            people.REFEREE,
                            people.SeatPerson(
                                f"referee:{row.referee_id}",
                                row.referee.person.full_name,
                            ),
                        )
                        for row in match.match_referees.all()
                    ],
                ),
            }
            if match in closed:
                item["problem"] = closed[match]
            waits = match.status == Match.Status.SCHEDULED or match.is_played
            if match.scheduled_start is None or (match.field_id is None and waits):
                # A start with no table is not on the grid either: it waits in the tray. So does
                # a played match taken off the calendar or left without a field, under its own
                # heading (``done``), so it can be dragged onto a field.
                if waits:
                    out.append({**item, **IN_THE_TRAY})
                continue
            out.append({**item, **shown.slot(ctx)})
        return out
