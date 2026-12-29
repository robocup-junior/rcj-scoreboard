"""Calendar items on the calendar (#553): the ``"event"`` provider of ``core.calendar.feed``.

An item shows when it is for the whole competition or for a league the caller may see. Viewers
who may not see drafts get the published view (``core.team_events.service.published_view``): no name,
place, time or count of a draft. Staff text never goes in; who runs an item only for a caller
who sees the schedule (``FeedContext.people``).
"""

from __future__ import annotations

import datetime

from core.calendar.feed import FeedContext, minutes, register
from core.models import Field
from core.people import seats as people
from core.roles import Cap
from core.team_events.categories import categories_of, shown_label
from core.team_events.display import calendar_events, published_view
from core.team_events.models import TeamEvent
from core.team_events.overlaps import conflict_count
from core.team_events.service import (
    audiences,
    calendar_league_ids,
    can_edit_event,
    can_see_drafts,
    editable_leagues,
    event_league_ids,
)
from core.team_events.writes import event_can_publish


def scope_of(event) -> dict:
    """The event's scope as ids: ``kind`` is competition, discipline, league, team (one team),
    group (several teams) or mixed."""
    disciplines = event.discipline_list
    leagues = [lg.pk for lg in event.leagues.all()]
    teams = [t.pk for t in event.teams.all()]
    parts = bool(disciplines) + bool(leagues) + bool(teams)
    if parts == 0:
        kind = "competition"
    elif parts > 1:
        kind = "mixed"
    elif disciplines:
        kind = "discipline"
    elif leagues:
        kind = "league"
    else:
        kind = "team" if len(teams) == 1 else "group"
    return {"kind": kind, "disciplines": disciplines, "leagues": leagues, "teams": teams}


def segments(ctx: FeedContext, start, end) -> list[dict]:
    """The pieces of ``start``-``end`` on each day it covers, in the tournament's time zone. A day
    outside the tournament dates counts too: the calendar shows it, marked (``outside_days``)."""
    out = []
    day = ctx.local(start).date()
    while (day_start := datetime.datetime.combine(day, datetime.time(), tzinfo=ctx.tz)) < end:
        day_end = day_start + datetime.timedelta(days=1)
        a, b = max(start, day_start), min(end, day_end)
        end_minutes = 1440 if b >= day_end else minutes(ctx.local(b))
        out.append({"day": day.isoformat(), "start": minutes(ctx.local(a)), "end": end_minutes})
        day += datetime.timedelta(days=1)
    return out


def _seated(tournament, events) -> dict[int, list]:
    """``{event id: [(role, SeatPerson)]}`` from the prefetched seat rows (the live rows, also for a
    published view: who runs it is staff information, never in the snapshot)."""
    rows = {e.pk: list(e.teameventuser_set.all()) for e in events}
    names = people.user_names(tournament, {r.user_id for rs in rows.values() for r in rs})
    out = {}
    for event in events:
        out[event.pk] = [
            (r.role, people.SeatPerson(f"user:{r.user_id}", names.get(r.user_id, "")))
            for r in rows[event.pk]
        ] + [
            (
                r.role,
                people.SeatPerson(
                    f"referee:{r.referee_id}",
                    r.referee.person.full_name,
                ),
            )
            for r in event.teameventreferee_set.all()
        ]
    return out


class TeamEventsFeed:
    key = "event"

    def items(self, ctx: FeedContext) -> list[dict]:
        tournament, staff = ctx.tournament, ctx.staff
        mine = editable_leagues(staff, tournament)
        mine_ids = {league.pk for league in mine}
        host = Cap.TOURNAMENT_SETTINGS in staff.caps()
        rows = list(
            calendar_events(tournament).prefetch_related(
                "staff_referees",
                "staff_users",
                "teameventuser_set",
                "teameventreferee_set__referee__person",
            )
        )
        if ctx.without:
            rows = [e for e in rows if e.pk not in ctx.without or not e.is_draft]
            for event in rows:
                if event.pk in ctx.without:  # not saved: the calendar as it will be
                    event.status = TeamEvent.Status.CANCELLED
        if not can_see_drafts(staff, editable=mine):
            # Viewers see published events only: no name, place, time or count of a draft.
            rows = published_view([event for event in rows if not event.is_draft])
        team_league = {}
        for event in rows:
            for team in event.teams.all():
                team_league[team.pk] = team.league_id
        members = audiences([e for e in rows if not e.is_venue])
        # A cancelled item stays on the calendar but blocks nothing and clashes with nothing.
        conflicts = conflict_count(
            tournament,
            [e for e in rows if e.status != TeamEvent.Status.CANCELLED],
            without=ctx.without,
        )
        locked = tournament.is_archived
        seated = _seated(tournament, rows) if ctx.people_ok else {}
        shown = [
            f for f in ctx.locations if not f["leagues"] or set(f["leagues"]) & ctx.visible_ids
        ]
        group_of = {lg.pk: Field.group_for(lg) for lg in ctx.all_leagues}
        out = []
        cats = {c.key: c for c in categories_of(tournament)}
        for event in rows:
            event._category_labels = {k: c.label for k, c in cats.items()}
            first = cats.get(event.kind)
            team_league_ids = {team_league[t.pk] for t in event.teams.all()}
            drawn = calendar_league_ids(event, ctx.all_leagues, team_league_ids)  # None: all
            if drawn is not None and not drawn & ctx.visible_ids:
                continue
            league_ids = drawn or set()
            # The band (P-C4): the locations of the leagues in the scope, in those leagues'
            # groups; one listing no league serves every league of its group. A
            # whole-competition event spans every location.
            groups = {group_of[i] for i in league_ids if i in group_of}
            band_tables = [
                f["id"]
                for f in shown
                if event.is_competition_wide
                or (f["group"] in groups and (not f["leagues"] or set(f["leagues"]) & league_ids))
            ]
            may_edit = can_edit_event(staff, event, editable=mine) and not locked
            cancelled = event.status == TeamEvent.Status.CANCELLED
            editable = (
                may_edit and not cancelled
            )  # drag, select and bulk actions: not for a cancelled item
            start, end = ctx.local(event.starts_at), ctx.local(event.ends_at)
            out.append(
                {
                    "id": event.pk,
                    "token": event.updated_at.isoformat(),
                    "name": event.name,
                    "kind": event.kind,
                    "kindLabel": str(shown_label(event)),
                    "categories": list(event.categories or [event.kind]),
                    "colour": first.colour if first else "",
                    "scheduling": event.scheduling,
                    "venue": event.is_venue,
                    "info": event.is_info or event.kind == TeamEvent.Kind.INFO,
                    "draft": event.is_draft,
                    "pub": event.publish_state,
                    "public": event.public,
                    "scope": scope_of(event),
                    # The leagues whose calendar draws it (None: every league's); the scope
                    # columns above miss an audience of referees or volunteers only.
                    "drawnFor": None if drawn is None else sorted(drawn),
                    "start": event.starts_at.isoformat(),
                    "end": event.ends_at.isoformat(),
                    "startLocal": start.strftime("%Y-%m-%d %H:%M"),
                    "endLocal": end.strftime("%H:%M")
                    if start.date() == end.date()
                    else end.strftime("%Y-%m-%d %H:%M"),
                    "segments": segments(ctx, event.starts_at, event.ends_at),
                    "held": [] if cancelled else sorted(event.field_ids),
                    "locations": sorted(event.field_ids),
                    "cancelled": cancelled,
                    "table": min(event.field_ids) if event.field_ids else None,
                    "tables": band_tables,
                    "teamCount": len(members.get(event.pk, ())),
                    "conflicts": conflicts.get(event.pk, 0),
                    "people": ctx.people(people.needs_of(first), seated.get(event.pk, [])),
                    "edit": editable,
                    "publishable": may_edit
                    and event_can_publish(event)
                    and (
                        host
                        or bool(
                            event_league_ids(
                                event,
                                leagues=ctx.all_leagues,
                                team_league_ids=team_league_ids,
                            )
                            & mine_ids
                        )
                    ),
                    # A cancelled item still opens its edit page (that is where Reinstate is).
                    "url": ctx.url("tournament:team_event_edit", pk=event.pk) if may_edit else None,
                }
            )
        return out


register(TeamEventsFeed())
