"""Team events on the event calendar (#435 E6): a provider for ``core.calendar``.

Events never go through ``EventBlock`` (a day-level note with no teams). A day view shows an
event in the lane of the table it holds, or in a "Rooms" lane named by its free-text place;
a week view shows one band per day. Draft events show dashed, cancelled ones struck through.

Who sees what: an event shows to a caller who holds ``Cap.SCHEDULE_VIEW`` in one of the
event's leagues (its own and those of its single teams); an event for nobody shows to anyone
who may see a schedule at all. The editor link appears only for a caller who can edit all
of the event's leagues. Staff text is never in a row.
"""

from __future__ import annotations

from collections import defaultdict

from django.urls import reverse

from core.calendar import CalendarContext, CalItem, Lane, register
from core.models import Team
from core.roles import Cap
from core.team_event_models import TeamEvent
from core.team_events import audiences

ROOMS = "Rooms"
WEEK_LANE = "team_events"


def _lane_for(event) -> str:
    if event.field_id:
        return f"field:{event.field_id}"
    return f"place:{(event.place or 'unplaced').strip().lower()}"


class TeamEventCalendar:
    key = "team_events"

    def _events(self, ctx: CalendarContext):
        if "team_events" in ctx.cache:
            return ctx.cache["team_events"]
        first, _ = ctx.day_bounds(min(ctx.dates))
        _, last = ctx.day_bounds(max(ctx.dates))
        rows = list(
            TeamEvent.objects.filter(
                tournament=ctx.tournament, starts_at__lt=last, ends_at__gt=first
            )
            .select_related("field")
            .prefetch_related("leagues", "teams")
            .order_by("starts_at", "pk")
        )
        shown_ids = {league.pk for league in ctx.leagues}
        team_league = dict(
            Team.objects.filter(pk__in={t.pk for e in rows for t in e.teams.all()}).values_list(
                "pk", "league_id"
            )
        )
        all_leagues = list(ctx.tournament.leagues.all())
        visible = []
        for event in rows:
            league_ids = {league.pk for league in event.leagues.all()}
            league_ids |= {team_league[t.pk] for t in event.teams.all()}
            event.league_ids = league_ids
            if league_ids:
                if not league_ids & shown_ids:
                    continue
            elif ctx.league_filter is not None or not shown_ids:
                continue
            event.editable = bool(league_ids) and all(
                Cap.SCHEDULE_EDIT in ctx.staff.caps(league)
                for league in all_leagues
                if league.pk in league_ids
            )
            if not league_ids and Cap.TOURNAMENT_SETTINGS in ctx.staff.caps():
                event.editable = True
            visible.append(event)
        ctx.cache["team_events"] = visible
        ctx.cache["team_event_audience"] = audiences(visible)
        return visible

    def lanes(self, ctx: CalendarContext) -> list[Lane]:
        events = self._events(ctx)
        if ctx.view == "week":
            return [Lane(WEEK_LANE, "Team events", "Events")] if events else []
        lanes, seen = [], set()
        for event in events:
            key = _lane_for(event)
            if key in seen:
                continue
            seen.add(key)
            if event.field_id:
                lanes.append(Lane(key, event.field.name, "Soccer"))
            else:
                lanes.append(Lane(key, event.place or "No place yet", ROOMS))
        return lanes

    def items(self, ctx: CalendarContext) -> list[CalItem]:
        events = self._events(ctx)
        if ctx.view == "week":
            return self._bands(ctx, events)
        members = ctx.cache["team_event_audience"]
        items = []
        for event in events:
            teams = len(members.get(event.pk, ()))
            state = (
                "cancelled" if event.is_cancelled else "draft" if event.is_draft else "scheduled"
            )
            detail = event.get_kind_display() + (f" · {teams} team{'s' if teams != 1 else ''}")
            items.append(
                CalItem(
                    kind="team_event",
                    lane=_lane_for(event),
                    start=event.starts_at,
                    end=event.ends_at,
                    label=event.name,
                    detail=detail,
                    url=(
                        reverse(
                            "tournament:team_event_edit",
                            kwargs={"slug": ctx.tournament.slug, "pk": event.pk},
                        )
                        if event.editable
                        else None
                    ),
                    state=state,
                    source=self.key,
                    obj_id=event.pk,
                )
            )
        return items

    def _bands(self, ctx, events) -> list[CalItem]:
        """One band per day: "5 events", spanning the first start to the last end."""
        by_day = defaultdict(list)
        for event in events:
            by_day[ctx.local(event.starts_at).date()].append(event)
        items = []
        for day, rows in sorted(by_day.items()):
            if day not in ctx.dates:
                continue
            drafts = sum(1 for e in rows if e.is_draft)
            items.append(
                CalItem(
                    kind="team_event_band",
                    lane=WEEK_LANE,
                    start=min(e.starts_at for e in rows),
                    end=max(e.ends_at for e in rows),
                    label=f"{len(rows)} event{'s' if len(rows) != 1 else ''}",
                    detail=f"{drafts} draft" if drafts else "",
                    url=reverse("tournament:calendar", kwargs={"slug": ctx.tournament.slug})
                    + f"?view=day&date={day.isoformat()}",
                    state="draft" if drafts == len(rows) else "scheduled",
                    source=self.key,
                    obj_id=None,
                )
            )
        return items


register(TeamEventCalendar())
