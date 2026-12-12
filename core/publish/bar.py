"""The publish bar (MAIL-D a, MAIL-22 b): what is waiting to be published, for people who may
publish. One computation for every page that shows it.

Matches: published matches whose working values differ from their snapshot ("unpublished
changes", counted per stage for the to-do). Events: drafts and changed events, from
``core.publish.items`` (empty until P-C19 is forward). Never-published matches are not
changes; they have their own "publish the next round" to-do.
"""

from __future__ import annotations

import datetime as dt
from collections import defaultdict
from dataclasses import dataclass, field

from django.db.models.functions import Coalesce
from django.urls import reverse
from django.utils import timezone

from core.publish import items as publish_items
from core.roles import Cap  # noqa: F401

DEFAULT_SHORT_NOTICE_MINUTES = 60


@dataclass
class PublishBar:
    changes: int = 0
    changes_by_stage: dict = field(default_factory=dict)
    draft_events: int = 0
    changed_events: int = 0
    urgent_code: str = ""
    urgent_minutes: int | None = None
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
            out.append(f"{n} change{'s' if n != 1 else ''} not published")
        if self.draft_events:
            n = self.draft_events
            out.append(f"{n} calendar item{'s' if n != 1 else ''} not published")
        return out

    @property
    def urgent_text(self) -> str:
        if self.urgent_minutes is None:
            return ""
        return f"{self.urgent_code} starts in {self.urgent_minutes} min"


def short_notice_minutes(tournament) -> int:
    """The tournament's short-notice warning (P-S16a); 60 until that field is forward."""
    template = getattr(tournament, "schedule_template", None)
    return getattr(template, "short_notice_minutes", DEFAULT_SHORT_NOTICE_MINUTES)


def match_changes(tournament, league_ids, *, now=None):
    """``({stage id: count}, (minutes, code) | None)`` for published matches of those leagues
    whose working values differ from the published snapshot. The second is the changed match
    that starts soonest, if it starts within the short-notice warning time."""
    from soccer.models import Match, MatchReferee
    from soccer.publish.snapshot import row_has_changes

    now = now or timezone.now()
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
        )
    )
    if not rows:
        return {}, None
    referees = defaultdict(list)
    for match_id, referee_id, role in MatchReferee.objects.filter(
        match_id__in=[r["id"] for r in rows]
    ).values_list("match_id", "referee_id", "role"):
        referees[match_id].append([referee_id, role])
    by_stage: dict[int, int] = defaultdict(int)
    limit = dt.timedelta(minutes=short_notice_minutes(tournament))
    urgent = None
    for row in rows:
        row["referees"] = sorted(referees[row["id"]])
        if not row_has_changes(row):
            continue
        by_stage[row["stage_id"]] += 1
        start = row["scheduled_start"]
        if start and now <= start <= now + limit:
            minutes = int((start - now).total_seconds() // 60)
            if urgent is None or minutes < urgent[0]:
                urgent = (minutes, row["code"].partition(":")[2] or row["code"])
    return dict(by_stage), urgent


def build(tournament, editable_league_ids, *, events_ok=False, now=None) -> PublishBar:
    """The bar for someone who may edit the schedule of ``editable_league_ids`` (and, with
    ``events_ok``, the tournament's events); empty for everyone else."""
    if not editable_league_ids:
        return PublishBar()
    by_stage, urgent = match_changes(tournament, list(editable_league_ids), now=now)
    bar = PublishBar(changes=sum(by_stage.values()), changes_by_stage=by_stage)
    if events_ok:  # events are tournament-wide
        bar.draft_events, bar.changed_events = publish_items.event_counts(tournament)
    if urgent:
        bar.urgent_minutes, bar.urgent_code = urgent
    bar.review_url = reverse("tournament:calendar", kwargs={"slug": tournament.slug})
    return bar
