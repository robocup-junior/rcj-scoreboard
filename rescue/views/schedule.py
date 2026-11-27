"""Rescue schedule generation: the CSV Import and Generator tabs."""

import csv
import io
from contextlib import nullcontext
from datetime import datetime

from auditlog.models import LogEntry
from django.contrib import messages
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect
from django.utils import timezone
from django.utils.dateformat import format as date_format
from django.views.generic import TemplateView

from core.activity.audit import created_changes, import_context, log_bulk
from core.archive import lock_tournament
from core.mixins import CapabilityRequiredMixin, StageScopedMixin
from core.models import Field, tournament_tz
from core.roles import Cap
from core.teams.csv_import import ParsedImport, decode_upload
from rescue.forms import RescueCsvImportForm, RescueScheduleGeneratorForm
from rescue.models import RescueRound, RescueRun
from rescue.schedule_generator import generate_schedule
from rescue.views.guards import (
    _is_map_stage,
    _require_rescue_stage,
    _require_run_stage,
    _tournament_names,
)

_SESSION_PREVIEW_KEY = "rescue_schedule_preview"


class RescueScheduleView(CapabilityRequiredMixin, StageScopedMixin, TemplateView):
    """Bulk schedule creation: CSV Import + Generator tabs, both funnelling
    into the same preview -> execute commit step (migration plan Phase
    3a-D1). The preview lists every team, map and field."""

    required_caps = {"GET": Cap.SCHEDULE_VIEW, "POST": Cap.SCHEDULE_EDIT}

    template_name = "rescue/schedule.html"

    def _session_key(self, stage):
        return f"{_SESSION_PREVIEW_KEY}:{stage.pk}"

    def _imported_key(self, stage):
        """Set while the stashed preview came from a CSV (its runs are logged as imported)."""
        return f"{self._session_key(stage)}:csv"

    def _schedule_redirect(self, stage):
        return redirect(
            "rescue:stage_schedule",
            slug=self.tournament.slug,
            abbrev=stage.league.abbrev,
            pk=stage.pk,
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        stage = _require_run_stage(_require_rescue_stage(self.stage))
        ctx.update(
            {
                "tournament": self.tournament,
                "league": stage.league,
                "stage": stage,
                "has_maps": _is_map_stage(stage),
                "tab": kwargs.get("tab") or self.request.GET.get("tab", "generator"),
                "generator_form": kwargs.get("generator_form")
                or RescueScheduleGeneratorForm(stage=stage),
                "csv_form": kwargs.get("csv_form") or RescueCsvImportForm(),
                "preview": self._preview_rows(stage),
                "round_names": _tournament_names(RescueRound, stage),
                "map_names": list(stage.rescue_maps.values_list("name", flat=True)),
                "field_names": _tournament_names(Field, stage, group=Field.Group.RESCUE),
            }
        )
        return ctx

    def _preview_rows(self, stage):
        """The stashed preview with each start shown in the tournament's timezone."""
        rows = self.request.session.get(self._session_key(stage))
        if not rows:
            return rows
        tz = tournament_tz(self.tournament)
        return [
            {
                **r,
                "start_display": date_format(
                    datetime.fromisoformat(r["start_time"]).astimezone(tz), "D j M H:i"
                ),
            }
            for r in rows
        ]

    def post(self, request, *args, **kwargs):
        stage = _require_run_stage(_require_rescue_stage(self.stage))
        action = request.POST.get("action")
        if action == "generate":
            return self._generate(request, stage)
        if action == "import_csv":
            return self._import_csv(request, stage)
        if action == "execute":
            return self._execute(request, stage)
        raise Http404

    def _generate(self, request, stage):
        form = RescueScheduleGeneratorForm(request.POST, stage=stage)
        if not form.is_valid():
            ctx = self.get_context_data(generator_form=form, tab="generator")
            return self.render_to_response(ctx, status=400)
        data = form.cleaned_data
        try:
            runs = generate_schedule(
                teams=[t.name for t in data["teams"]],
                rounds=[r.name for r in data["rounds"]],
                fields=[f.name for f in data["fields_"]],
                maps=[m.name for m in data["maps"]],
                days=data["days"],
                slot_minutes=data["slot_minutes"],
                small_break_multiplier=data["small_break_multiplier"],
                lunch_minutes=data["lunch_minutes"],
                start_time=data["start_time"],
                schedule_mode=data["schedule_mode"],
                require_maps=_is_map_stage(stage),
            )
        except ValueError as exc:
            form.add_error(None, str(exc))
            ctx = self.get_context_data(generator_form=form, tab="generator")
            return self.render_to_response(ctx, status=400)

        preview = [
            {
                "round": r.round_name,
                "team": r.team_name,
                "map": r.map_name,
                "field": r.field_name,
                "start_time": r.start_time.isoformat(),
                "normalization_group": r.normalization_group,
            }
            for r in runs
        ]
        request.session[self._session_key(stage)] = preview
        request.session[self._slot_key(stage)] = data["slot_minutes"]
        request.session.pop(self._imported_key(stage), None)
        messages.info(request, f"Generated {len(preview)} runs. Review, then Execute to commit.")
        return self._schedule_redirect(stage)

    def _import_csv(self, request, stage):
        form = RescueCsvImportForm(request.POST, request.FILES)
        if not form.is_valid():
            ctx = self.get_context_data(csv_form=form, tab="csv")
            return self.render_to_response(ctx, status=400)
        raw = decode_upload(request.FILES["file"])
        if isinstance(raw, ParsedImport):
            form.add_error("file", " ".join(raw.file_errors))
            ctx = self.get_context_data(csv_form=form, tab="csv")
            return self.render_to_response(ctx, status=400)
        reader = csv.DictReader(io.StringIO(raw))
        base_columns = {"Round", "Team", "Field", "StartTime", "NormalizationGroupId"}
        expected = base_columns | {"Map"} if _is_map_stage(stage) else base_columns
        if not expected.issubset(set(reader.fieldnames or [])):
            form.add_error(
                "file",
                "CSV must have columns: " + ", ".join(sorted(expected)),
            )
            ctx = self.get_context_data(csv_form=form, tab="csv")
            return self.render_to_response(ctx, status=400)

        tz = tournament_tz(self.tournament)
        preview = []
        errors = []
        for i, row in enumerate(reader, start=2):
            start_raw = (row.get("StartTime") or "").strip()
            try:
                start = datetime.fromisoformat(start_raw)
            except ValueError:
                errors.append(f"Row {i}: invalid StartTime {start_raw!r} (use ISO 8601).")
                continue
            if timezone.is_naive(start):
                start = timezone.make_aware(start, tz)
            preview.append(
                {
                    "round": (row.get("Round") or "").strip(),
                    "team": (row.get("Team") or "").strip(),
                    "map": (row.get("Map") or "").strip(),
                    "field": (row.get("Field") or "").strip(),
                    "start_time": start.isoformat(),
                    "normalization_group": (row.get("NormalizationGroupId") or "").strip(),
                }
            )
        if errors:
            form.add_error("file", " ".join(errors[:5]))
            ctx = self.get_context_data(csv_form=form, tab="csv")
            return self.render_to_response(ctx, status=400)

        request.session[self._session_key(stage)] = preview
        request.session.pop(self._slot_key(stage), None)
        request.session[self._imported_key(stage)] = True
        messages.info(request, f"Parsed {len(preview)} rows. Review, then Execute to commit.")
        return self._schedule_redirect(stage)

    def _slot_key(self, stage):
        return f"{self._session_key(stage)}:slot"

    def _record_slot_length(self, request, stage, preview):
        """A generated schedule's slot length becomes its rounds' run length (the one team
        events check overlaps against). An imported schedule carries none and changes nothing."""
        minutes = request.session.get(self._slot_key(stage))
        if not minutes:
            return
        names = {row["round"] for row in preview}
        for round_ in RescueRound.objects.filter(
            tournament=self.tournament, name__in=names
        ).exclude(slot_minutes=minutes):
            round_.slot_minutes = minutes
            round_.save(update_fields=["slot_minutes"])

    def _execute(self, request, stage):
        key = self._session_key(stage)
        preview = request.session.get(key)
        if not preview:
            messages.error(request, "Nothing to execute -- generate or import a schedule first.")
            return self._schedule_redirect(stage)

        imported = request.session.get(self._imported_key(stage), False)
        marker = import_context("rescue_csv") if imported else nullcontext()
        with marker, transaction.atomic():
            lock_tournament(self.tournament.pk)  # re-checks the archive (#213)
            tournament_id = stage.league.tournament_id
            rounds_by_name = {
                r.name: r for r in RescueRound.objects.filter(tournament_id=tournament_id)
            }
            fields_by_name = {
                f.name: f
                for f in Field.objects.filter(tournament_id=tournament_id, group=Field.Group.RESCUE)
            }
            usable = set(
                Field.usable_by(stage.league).filter(is_test=False).values_list("pk", flat=True)
            )
            maps_by_name = {m.name: m for m in stage.rescue_maps.all()}
            teams_by_name = {t.name: t for t in stage.league.teams.all()}
            stage_needs_map = _is_map_stage(stage)

            to_create = []
            skipped = []
            for row in preview:
                field = fields_by_name.get(row["field"])
                map_ = maps_by_name.get(row["map"]) if row["map"] else None
                round_ = rounds_by_name.get(row["round"]) if row["round"] else None
                team = teams_by_name.get(row["team"]) if row["team"] else None
                reasons = []
                if field is None:
                    reasons.append(f"unknown field '{row['field']}'")
                elif field.is_test:
                    reasons.append(f"'{field.name}' is a test field")
                elif field.pk not in usable:
                    reasons.append(f"{stage.league.abbrev} may not use field '{field.name}'")
                if stage_needs_map and map_ is None:
                    reasons.append(f"unknown map '{row['map']}'")
                if row["round"] and round_ is None:
                    reasons.append(f"unknown round '{row['round']}'")
                if row["team"] and team is None:
                    reasons.append(f"unknown team '{row['team']}'")
                if reasons:
                    skipped.append(f"row {len(skipped) + len(to_create) + 1}: {', '.join(reasons)}")
                    continue
                to_create.append(
                    RescueRun(
                        stage=stage,
                        round=round_,
                        team=team,
                        field=field,
                        map=map_,
                        start_time=row["start_time"],
                        normalization_group=str(row["normalization_group"]),
                    )
                )

            RescueRun.objects.bulk_create(to_create)
            log_bulk(
                to_create,
                action=LogEntry.Action.CREATE,
                actor=request.user,
                changes_for=created_changes,
            )
            self._record_slot_length(request, stage, preview)
            del request.session[key]
            request.session.pop(self._slot_key(stage), None)
            request.session.pop(self._imported_key(stage), None)

        if skipped:
            messages.warning(
                request,
                f"Committed {len(to_create)} runs. Skipped {len(skipped)} rows: "
                + "; ".join(skipped),
            )
        else:
            messages.success(request, f"Committed {len(to_create)} runs.")
        return redirect(
            "rescue:stage_runs", slug=self.tournament.slug, abbrev=stage.league.abbrev, pk=stage.pk
        )
