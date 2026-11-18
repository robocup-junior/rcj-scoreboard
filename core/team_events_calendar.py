"""Calendar events on the event calendar (#435 E6, merged with the old event blocks): a
provider for ``core.calendar``.

A venue-level event (blocked period, lunch, soft block, note) spans every column of its day.
Any other event shows in the lane of the first location it holds (fields under their group,
rooms under "Rooms"), else in a "No location yet" lane; a week view shows one band per day. Draft events show dashed, cancelled ones
struck through.

Who sees what: an event for the whole competition shows to anyone on the page (as the old blocks did); any other
event shows to a caller who may see the schedule of one of the leagues in its scope (its
leagues, the leagues of its disciplines and those of its single teams). The editor link
appears for a caller who may edit the event (``core.team_events.can_edit_event``: hosts any
event, anyone who may schedule any event but a whole-competition one). Staff text is never in
a row.
"""

from __future__ import annotations

from collections import defaultdict
from urllib.parse import urlencode

from django.urls import reverse

from core.calendar import ALL_LANES, CalendarContext, CalItem, Lane, register
from core.models import Field, Team
from core.team_event_models import TeamEvent
from core.team_events import (
    audiences,
    can_edit_event,
    can_see_drafts,
    editable_leagues,
    scope_league_ids,
)

ROOMS = "Rooms"
WEEK_LANE = "team_events"

_VENUE_DETAIL = {
    TeamEvent.Kind.BLOCKED: "Avoid: nothing is scheduled automatically",
    TeamEvent.Kind.LUNCH: "Lunch window",
    TeamEvent.Kind.INFO: "Note",
    TeamEvent.Kind.SOFT: "Try to avoid: scheduling here by hand asks you to confirm",
}


def _lane_for(event) -> str:
    held = event.held_fields
    if held:
        return f"field:{held[0].pk}"
    return "unplaced"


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
            .prefetch_related("leagues", "teams", "fields")
            .order_by("starts_at", "pk")
        )
        shown_ids = {league.pk for league in ctx.leagues}
        all_leagues = list(ctx.tournament.leagues.all())
        team_league = dict(
            Team.objects.filter(pk__in={t.pk for e in rows for t in e.teams.all()}).values_list(
                "pk", "league_id"
            )
        )
        mine = editable_leagues(ctx.staff, ctx.tournament)
        if not can_see_drafts(ctx.staff, editable=mine):
            rows = [event for event in rows if not event.is_draft]
        visible = []
        for event in rows:
            event.scope_leagues = scope_league_ids(event, all_leagues)  # None: everyone
            league_ids = set(event.scope_leagues or ())
            league_ids |= {team_league[t.pk] for t in event.teams.all()}
            event.league_ids = league_ids
            if not event.is_competition_wide and not league_ids & shown_ids:
                continue
            event.editable = can_edit_event(ctx.staff, event, editable=mine)
            visible.append(event)
        ctx.cache["team_events"] = visible
        ctx.cache["team_event_audience"] = audiences([e for e in visible if not e.is_venue])
        return visible

    def lanes(self, ctx: CalendarContext) -> list[Lane]:
        events = [e for e in self._events(ctx) if not e.is_venue]
        if ctx.view == "week":
            return [Lane(WEEK_LANE, "Calendar items", "Calendar items")] if events else []
        lanes, seen = [], set()
        for event in events:
            key = _lane_for(event)
            if key in seen:
                continue
            seen.add(key)
            held = event.held_fields
            if held:
                group = ROOMS if held[0].group == Field.Group.ROOM else held[0].get_group_display()
                lanes.append(Lane(key, held[0].name, group))
            else:
                lanes.append(Lane(key, "No location yet", ROOMS))
        return lanes

    def _edit_url(self, ctx, event):
        if not event.editable or ctx.tournament.is_archived:
            return None
        url = reverse(
            "tournament:team_event_edit", kwargs={"slug": ctx.tournament.slug, "pk": event.pk}
        )
        return f"{url}?{urlencode({'next': ctx.return_to})}" if ctx.return_to else url

    def items(self, ctx: CalendarContext) -> list[CalItem]:
        from core.event_categories import attach_labels

        events = attach_labels(ctx.tournament, self._events(ctx))
        venue = [e for e in events if e.is_venue]
        rest = [e for e in events if not e.is_venue]
        items = self._venue_items(ctx, venue)
        if ctx.view == "week":
            return items + self._bands(ctx, rest)
        members = ctx.cache["team_event_audience"]
        for event in rest:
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
                    url=self._edit_url(ctx, event),
                    state=state,
                    source=self.key,
                    obj_id=event.pk,
                )
            )
        return items

    def _venue_items(self, ctx, events) -> list[CalItem]:
        items = []
        for event in events:
            if event.is_cancelled:
                continue
            # A league filter hides the events of the other leagues, never the whole-competition ones.
            if (
                ctx.league_filter is not None
                and event.scope_leagues is not None
                and ctx.league_filter.pk not in event.scope_leagues
            ):
                continue
            leagues = sorted(
                (lg for lg in ctx.tournament.leagues.all() if lg.pk in (event.scope_leagues or ())),
                key=lambda lg: lg.abbrev,
            )
            label = (
                f"{event.name} · {', '.join(lg.abbrev for lg in leagues)}"
                if leagues
                else event.name
            )
            items.append(
                CalItem(
                    kind=event.kind,
                    lane=ALL_LANES,
                    start=event.starts_at,
                    end=event.ends_at,
                    label=label,
                    detail=_VENUE_DETAIL.get(event.kind, ""),
                    url=self._edit_url(ctx, event),
                    source=self.key,
                    obj_id=event.pk,
                    state="scoped" if event.scope_leagues is not None else "",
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
                    label=f"{len(rows)} calendar item{'s' if len(rows) != 1 else ''}",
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
