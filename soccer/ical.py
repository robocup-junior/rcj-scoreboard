"""Soccer matches as iCal export items (#411)."""

from __future__ import annotations

import datetime as dt

from django.core.exceptions import ObjectDoesNotExist

from core.ical.export import ExportItem, ExportRequest
from core.models import Stage
from soccer.models import Match
from soccer.scheduling import effective_match_duration

_FALLBACK_DURATION = dt.timedelta(minutes=20)


def match_queryset(leagues):
    """Placed, playable, published matches of ``leagues``: no byes, cancelled rows or draft
    stages (the rule of ``core.team_schedule.team_schedule(public=True)``). One query."""
    return (
        Match.objects.filter(stage__league__in=leagues, scheduled_start__isnull=False, is_bye=False)
        .exclude(status=Match.Status.CANCELLED)
        .exclude(stage__status=Stage.Status.DRAFT)
        .select_related(
            "stage__league__schedule_overrides",
            "stage__league__tournament__schedule_template",
            "home_team",
            "away_team",
            "field",
        )
    )


def duration_of(match) -> dt.timedelta:
    try:
        return effective_match_duration(match)
    except ObjectDoesNotExist:
        return _FALLBACK_DURATION


def side_name(team, placeholder: str) -> str:
    return team.name if team else (placeholder or "TBD")


def _referee_items(referee) -> list[ExportItem]:
    """A referee's own assignments: role, field and the two sides. No co-referee names."""
    from core.schedule import referee_assignments_qs

    items = []
    for assignment in referee_assignments_qs([referee.pk]).select_related(
        "match__stage__league__schedule_overrides",
        "match__stage__league__tournament__schedule_template",
    ):
        match = assignment.match
        if (
            match.scheduled_start is None
            or match.is_bye
            or match.status == Match.Status.CANCELLED
            or match.stage.status == Stage.Status.DRAFT
        ):
            continue
        league = match.stage.league
        items.append(
            ExportItem(
                key=f"match-{match.pk}",
                summary=(
                    f"Referee ({assignment.get_role_display()}): "
                    f"{side_name(match.home_team, match.home_placeholder)} v "
                    f"{side_name(match.away_team, match.away_placeholder)} ({league.abbrev})"
                ),
                starts_at=match.scheduled_start,
                ends_at=match.scheduled_start + duration_of(match),
                location=match.field.name if match.field else "",
                categories=(league.abbrev, "Referee"),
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
                    f"Soccer: {side_name(match.home_team, match.home_placeholder)} v "
                    f"{side_name(match.away_team, match.away_placeholder)} ({league.abbrev})"
                ),
                starts_at=match.scheduled_start,
                ends_at=match.scheduled_start + duration_of(match),
                location=match.field.name if match.field else "",
                categories=(league.abbrev, "Match"),
            )
        )
    return items
