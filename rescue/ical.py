"""Rescue runs as iCal export items (#411)."""

from __future__ import annotations

import datetime as dt

from core.ical.export import ExportItem, ExportRequest
from core.models import Stage
from rescue.models import RescueRun

_DEFAULT_RUN = dt.timedelta(seconds=480)  # the RescueRound default


def run_queryset(leagues):
    return (
        RescueRun.objects.filter(
            stage__league__in=leagues, start_time__isnull=False, team__isnull=False
        )
        .exclude(status=RescueRun.Status.CANCELLED)
        .exclude(stage__status=Stage.Status.DRAFT)
        .select_related("stage__league", "round", "field", "team")
    )


def export_items(request: ExportRequest) -> list[ExportItem]:
    if request.scope not in ("event", "league"):
        return []
    items = []
    for run in run_queryset(request.leagues):
        league = run.stage.league
        length = dt.timedelta(seconds=run.round.duration_seconds) if run.round_id else _DEFAULT_RUN
        items.append(
            ExportItem(
                key=f"run-{run.pk}",
                summary=f"Rescue: {run.team.name} ({league.abbrev})",
                starts_at=run.start_time,
                ends_at=run.start_time + length,
                location=run.field.name,
                categories=(league.abbrev, "Run"),
            )
        )
    return items
