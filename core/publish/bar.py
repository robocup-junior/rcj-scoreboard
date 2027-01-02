"""The publish bar (MAIL-D a, MAIL-22 b, MAIL-7 a): what is waiting to be published, for people
who may publish. One computation for every page that shows it.

Matches: published matches whose working values differ from their snapshot ("unpublished
changes", counted per stage for the to-do). Events: drafts and changed events, from
``core.publish.items`` (empty until P-C19 is forward). Never-published matches are not
changes; they have their own "publish the next round" to-do.

The bar says when the newest of them came in (its last save) and names the most urgent one:
the one that starts soonest (or, when all have started, the one that started last), with a
link to it on the calendar. "Review on the calendar" opens the calendar with the published
chips switched on and the waiting items selected (``?review=1``, see
``core.calendar.filters`` and ``static/js/calendar_app.js``).
"""

from __future__ import annotations

import datetime as dt
from collections import defaultdict
from dataclasses import dataclass, field
from urllib.parse import urlencode

from django.db.models import prefetch_related_objects
from django.db.models.functions import Coalesce
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import ngettext

from core.calendar.hours import day_time
from core.publish import state as publish_state

DEFAULT_SHORT_NOTICE_MINUTES = 60


@dataclass(frozen=True)
class Waiting:
    """An item waiting for Publish. ``key`` names it as the calendar does (``match:7``,
    ``event:3``); ``changed_at`` is its last save. ``on_calendar`` is False for an item the
    calendar does not draw (a match called off or withdrawn, an item for named people only): it
    counts, but is never the urgent one."""

    key: str
    label: str
    start: dt.datetime | None
    changed_at: dt.datetime | None
    on_calendar: bool = True


@dataclass
class PublishBar:
    changes: int = 0
    changes_by_stage: dict = field(default_factory=dict)
    draft_events: int = 0
    changed_events: int = 0
    newest: dt.datetime | None = None
    newest_text: str = ""
    urgent: Waiting | None = None
    urgent_minutes: int | None = None  # set when it starts within the short-notice warning time
    urgent_when: str = ""
    review_url: str = ""

    @property
    def total_changes(self) -> int:
        return self.changes + self.changed_events

    @property
    def visible(self) -> bool:
        return bool(self.total_changes or self.draft_events)

    @property
    def parts(self) -> list[str]:
        out = []
        if self.total_changes:
            n = self.total_changes
            out.append(
                ngettext("%(n)s change not published", "%(n)s changes not published", n) % {"n": n}
            )
        if self.draft_events:
            n = self.draft_events
            out.append(
                ngettext(
                    "%(n)s calendar item not published", "%(n)s calendar items not published", n
                )
                % {"n": n}
            )
        return out

    @property
    def urgent_text(self) -> str:
        """``"01, Sat 10:30 (starts in 25 min)"``; empty without an urgent item."""
        if self.urgent is None:
            return ""
        text = self.urgent.label + (f", {self.urgent_when}" if self.urgent_when else "")
        if self.urgent_minutes is not None:
            text = _("%(item)s (starts in %(minutes)s min)") % {
                "item": text,
                "minutes": self.urgent_minutes,
            }
        return text


def short_notice_minutes(tournament) -> int:
    """The tournament's short-notice warning (P-S16a); 60 until that field is forward."""
    template = getattr(tournament, "schedule_template", None)
    return getattr(template, "short_notice_minutes", DEFAULT_SHORT_NOTICE_MINUTES)


def match_changes(tournament, league_ids):
    """``({stage id: count}, [Waiting])`` for published matches of those leagues whose working
    values differ from the published snapshot. A match's last change is its last save or its
    newest referee, whichever is later: assigning a referee does not save the match."""
    from soccer.models import Match, MatchReferee
    from soccer.publish.snapshot import row_has_changes

    rows = list(
        Match.objects.filter(
            stage__league_id__in=league_ids,
            stage__league__tournament=tournament,
            visibility="published",
        )
        .annotate(
            effective_duration=Coalesce(
                "duration",
                "stage__league__schedule_overrides__match_duration",
                "stage__league__tournament__schedule_template__default_match_duration",
            )
        )
        .values(
            "effective_duration",
            "id",
            "code",
            "stage_id",
            "scheduled_start",
            "duration",
            "field_id",
            "home_team_id",
            "away_team_id",
            "home_placeholder",
            "away_placeholder",
            "hide_placeholders",
            "status",
            "visibility",
            "published_snapshot",
            "updated_at",
        )
    )
    if not rows:
        return {}, []
    referees = defaultdict(list)
    assigned: dict[int, dt.datetime] = {}
    for match_id, referee_id, role, assigned_at in MatchReferee.objects.filter(
        match_id__in=[r["id"] for r in rows]
    ).values_list("match_id", "referee_id", "role", "assigned_at"):
        referees[match_id].append([referee_id, role])
        assigned[match_id] = max(assigned.get(match_id, assigned_at), assigned_at)
    by_stage: dict[int, int] = defaultdict(int)
    waiting = []
    off_calendar = {Match.Status.CANCELLED, Match.Status.WITHDRAWN_FORFEIT}  # SoccerFeed.items
    for row in rows:
        row["referees"] = sorted(referees[row["id"]])
        updated_at = row.pop("updated_at")  # not a published value
        if not row_has_changes(row):
            continue
        by_stage[row["stage_id"]] += 1
        waiting.append(
            Waiting(
                key=f"match:{row['id']}",
                label=row["code"].partition(":")[2] or row["code"],
                start=row["scheduled_start"],
                changed_at=max(updated_at, assigned.get(row["id"], updated_at)),
                on_calendar=row["status"] not in off_calendar,
            )
        )
    return dict(by_stage), waiting


def most_urgent(waiting, now) -> Waiting | None:
    """The item that starts soonest; when all have started, the one that started last; one
    without a time only when no item has one."""
    timed = [w for w in waiting if w.start is not None]
    upcoming = [w for w in timed if w.start >= now]
    if upcoming:
        return min(upcoming, key=lambda w: w.start)
    if timed:
        return max(timed, key=lambda w: w.start)
    return waiting[0] if waiting else None


def ago(delta: dt.timedelta) -> str:
    minutes = int(delta.total_seconds() // 60)
    if minutes < 1:
        return _("just now")
    if minutes < 60:
        return _("%(minutes)s min ago") % {"minutes": minutes}
    hours = minutes // 60
    if hours < 48:
        return _("%(hours)s h ago") % {"hours": hours}
    return _("%(days)s days ago") % {"days": hours // 24}


def build(tournament, editable_league_ids, *, events_ok=False, host=False, now=None) -> PublishBar:
    """The bar for someone who may edit the schedule of ``editable_league_ids`` (and, with
    ``events_ok``, the events they may publish: a ``host`` every event, anyone else those that
    touch one of their leagues, as on the calendar); empty for everyone else."""
    from core.models import tournament_tz
    from core.team_events.service import calendar_league_ids, event_league_ids

    if not editable_league_ids:
        return PublishBar()
    now = now or timezone.now()
    by_stage, waiting = match_changes(tournament, list(editable_league_ids))
    bar = PublishBar(changes=sum(by_stage.values()), changes_by_stage=by_stage)
    if events_ok:
        rows = [
            row
            for row in publish_state.event_states(tournament)
            if row.state in (publish_state.DRAFT, publish_state.CHANGED)
        ]
        if rows:  # what the scope checks below read, in two queries
            prefetch_related_objects([row.event for row in rows], "leagues", "teams")
            leagues, mine = list(tournament.leagues.all()), set(editable_league_ids)
        for row in rows:
            event = row.event
            team_league_ids = {team.league_id for team in event.teams.all()}
            if not host and (
                event.is_competition_wide
                or not event_league_ids(event, leagues=leagues, team_league_ids=team_league_ids)
                & mine
            ):
                continue  # the calendar does not let them publish it (TeamEventsFeed)
            if row.state == publish_state.DRAFT:
                bar.draft_events += 1
            else:
                bar.changed_events += 1
            drawn = calendar_league_ids(event, leagues, team_league_ids)
            waiting.append(
                Waiting(
                    f"event:{event.pk}",
                    event.name,
                    event.starts_at,
                    event.updated_at,
                    on_calendar=drawn is None or bool(drawn),
                )
            )
    if not waiting:
        return bar
    tz = tournament_tz(tournament)
    stamps = [w.changed_at for w in waiting if w.changed_at is not None]
    if stamps:
        bar.newest = max(stamps)
        local = bar.newest.astimezone(tz)
        bar.newest_text = _("newest came in %(ago)s (%(when)s)") % {
            "ago": ago(now - bar.newest),
            "when": day_time(local),
        }
    bar.urgent = most_urgent([w for w in waiting if w.on_calendar], now)
    query = {"review": 1}
    if bar.urgent is not None:
        query["focus"] = bar.urgent.key
        start = bar.urgent.start
        if start is not None:
            bar.urgent_when = day_time(start.astimezone(tz))
            if now <= start <= now + dt.timedelta(minutes=short_notice_minutes(tournament)):
                bar.urgent_minutes = int((start - now).total_seconds() // 60)
    calendar = reverse("tournament:calendar", kwargs={"slug": tournament.slug})
    bar.review_url = f"{calendar}?{urlencode(query)}"
    return bar
