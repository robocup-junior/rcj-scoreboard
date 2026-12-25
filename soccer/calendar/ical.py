"""Soccer matches as iCal export items (#411)."""

from __future__ import annotations

import datetime as dt

from django.core.exceptions import ObjectDoesNotExist

from core.ical.export import ExportItem, ExportRequest
from soccer.models import Match
from soccer.publish.snapshot import published_view
from soccer.schedule.timing import effective_match_duration

_FALLBACK_DURATION = dt.timedelta(minutes=20)


def match_queryset(leagues):
    """Placed, playable, published matches of ``leagues`` as the public sees them (the published
    snapshot): no byes, cancelled rows or internal matches (the rule of
    ``core.teams.schedule.team_schedule(public=True)``). A list; one query plus two for the
    snapshot's teams and fields."""
    rows = published_view(
        Match.objects.filter(stage__league__in=leagues, is_bye=False)
        .published()
        .select_related(
            "stage__league__schedule_overrides",
            "stage__league__tournament__schedule_template",
            "home_team",
            "away_team",
            "field",
        )
    )
    return [m for m in rows if m.scheduled_start is not None and m.status != Match.Status.CANCELLED]


def duration_of(match) -> dt.timedelta:
    try:
        return effective_match_duration(match)
    except ObjectDoesNotExist:
        return _FALLBACK_DURATION


def public_side_name(match, side: str) -> str:
    """The side as the public feeds show it: honours "hide placeholders"."""
    return match.side_label_for_teams(side)


def _referee_items(referee) -> list[ExportItem]:
    """A referee's own assignments: role, field and the two sides. No co-referee names.

    The feed is a link, so like the notifications it carries published matches only, as last
    published: the snapshot's referees and roles and "hide placeholders" included, so it
    changes only when a schedule is published (PB-045). The pages also show a referee their
    internal matches; see ``docs/visibility-matrix.md``."""
    from core.referees.schedule import published_assignments

    items = []
    # One batch for the snapshot's teams and fields, not two queries per assignment (V8-7).
    assignments = published_assignments(
        [referee.pk],
        "stage__league__schedule_overrides",
        "stage__league__tournament__schedule_template",
    )
    for assignment in assignments:
        match = assignment.match
        if (
            match.scheduled_start is None
            or match.is_bye
            or match.status == Match.Status.CANCELLED
            or not match.is_published
        ):
            continue
        league = match.stage.league
        items.append(
            ExportItem(
                key=f"match-{match.pk}",
                summary=(
                    f"Referee ({assignment.get_role_display()}): "
                    f"{public_side_name(match, 'home')} v {public_side_name(match, 'away')} "
                    f"({league.abbrev})"
                ),
                starts_at=match.scheduled_start,
                ends_at=match.scheduled_start + duration_of(match),
                location=match.field.name if match.field else "",
                categories=(league.abbrev, "Referee"),
                finished=match.status in Match.TERMINAL_STATUSES,
            )
        )
    return items


def export_items(request: ExportRequest) -> list[ExportItem]:
    if request.scope == "referee" and request.referee is not None:
        return _referee_items(request.referee)
    if request.scope not in ("event", "league"):
        return []
    items = []
    for match in match_queryset(request.leagues):
        league = match.stage.league
        items.append(
            ExportItem(
                key=f"match-{match.pk}",
                summary=(
                    f"Soccer: {public_side_name(match, 'home')} v "
                    f"{public_side_name(match, 'away')} ({league.abbrev})"
                ),
                starts_at=match.scheduled_start,
                ends_at=match.scheduled_start + duration_of(match),
                location=match.field.name if match.field else "",
                categories=(league.abbrev, "Match"),
                finished=match.status in Match.TERMINAL_STATUSES,
            )
        )
    return items
