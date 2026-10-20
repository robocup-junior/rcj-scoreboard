"""Bulk referee CSV / JSON import: upload + preview, then a transactional confirm. Host-only."""

import datetime
import logging
import zoneinfo

from django.contrib import messages
from django.db import IntegrityError, transaction
from django.shortcuts import redirect, render
from django.views import View
from django.views.generic.edit import FormView

from core.crud import FormPageMixin
from core.forms.referee import RefereeImportUploadForm
from core.mixins import HostRequiredMixin, TournamentScopedMixin
from core.models import League, Team, Tournament
from core.referee_import import (
    assignment_problems,
    format_window,
    normalize_name,
    parse_referee_file,
)
from soccer.models import (
    Referee,
    RefereeAvailability,
    RefereeLeagueEligibility,
    RefereeTeamConflict,
)

logger = logging.getLogger(__name__)

# ``ParsedRow.diff`` keys, in the words the upload guide uses.
_DIFF_LABELS = {
    "eligible_leagues": "leagues",
    "available_windows": "available",
    "cannot_host": "can't referee",
}
# ``ParsedRow.errors`` keys: the file's columns plus the row-level checks.
_ERROR_LABELS = {
    "first_name": "First name",
    "last_name": "Last name",
    "active": "Active",
    "position": "Position",
    "eligible_leagues": "Leagues",
    "available_windows": "Available",
    "cannot_host": "Can't referee",
    "name": "Name",
    "assignments": "Match assignments",
    "__all__": "Row",
}
# ``ParsedRow.data`` key -> the file column that supplies it.
_COLUMN_OF = {
    "active": "active",
    "position": "position",
    "league_ids": "eligible_leagues",
    "windows": "available_windows",
    "conflict_team_ids": "cannot_host",
}
_MAX_PROBLEMS_SHOWN = 3


def _session_key_for(tournament):
    return f"referee_import:{tournament.pk}"


def _full_name(data) -> str:
    return f"{data['first_name']} {data['last_name']}".strip()


def _display_rows(rows, tournament) -> list[dict]:
    """JSON-safe preview rows: league codes, team names and windows already spelled out."""
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    leagues = dict(League.objects.filter(tournament=tournament).values_list("pk", "abbrev"))
    teams = dict(Team.objects.filter(league__tournament=tournament).values_list("pk", "name"))
    display = []
    for row in rows:
        data = row.data
        display.append(
            {
                "row_number": row.row_number,
                "action": row.action,
                "name": _full_name(data),
                "leagues": [leagues.get(pk, f"#{pk}") for pk in data.get("league_ids", [])],
                "windows": [
                    format_window(
                        datetime.datetime.fromisoformat(start),
                        datetime.datetime.fromisoformat(end),
                        tz,
                    )
                    for start, end in data.get("windows", [])
                ],
                "teams": [teams.get(pk, f"#{pk}") for pk in data.get("conflict_team_ids", [])],
                "errors": [(_ERROR_LABELS.get(key, key), text) for key, text in row.errors.items()],
                "changes": [(_DIFF_LABELS[key], text) for key, text in row.diff.items()],
            }
        )
    return display


def _preview_context(view, display_rows, summary, **extra) -> dict:
    overwrites = [row for row in display_rows if row["action"] == "update"]
    return {
        **view.scope_context(),
        "rows": display_rows,
        "summary": summary,
        "has_errors": summary["error"] > 0,
        "overwrites": overwrites,
        "importable": summary["create"] + summary["update"],
        **extra,
    }


class RefereeImportUploadView(FormPageMixin, HostRequiredMixin, TournamentScopedMixin, FormView):
    """Whole-file errors re-render the upload form; otherwise show the preview.

    Only a preview without row errors is stashed in the session for confirm.
    """

    form_class = RefereeImportUploadForm
    template_name = "referee/import_upload.html"
    submit_label = "Preview import"

    def get_form_title(self):
        return "Import referees"

    def get_cancel_url(self):
        return self.url("tournament:referee_list")

    def form_valid(self, form):
        upload = form.cleaned_data["file"]
        parsed = parse_referee_file(upload, upload.name, self.tournament)
        if parsed.file_errors:
            return self.render_to_response(
                self.get_context_data(form=form, file_errors=parsed.file_errors)
            )

        display_rows = _display_rows(parsed.rows, self.tournament)
        context = _preview_context(self, display_rows, parsed.summary)
        if not context["has_errors"]:
            self.request.session[_session_key_for(self.tournament)] = {
                "rows": [
                    {
                        "row_number": row.row_number,
                        "action": row.action,
                        "data": row.data,
                        "existing_pk": row.existing_pk,
                    }
                    for row in parsed.rows
                ],
                "summary": parsed.summary,
                "columns": sorted(parsed.columns),
                "overwrite_count": parsed.summary["update"],
                "preview_rows": display_rows,
            }
        return render(self.request, "referee/import_preview.html", context)


class _ImportAborted(Exception):
    """Raised inside the transaction to roll back with a user-facing reason."""


class RefereeImportConfirmView(HostRequiredMixin, TournamentScopedMixin, View):
    """Apply the stashed rows atomically; overwrites need an explicit tick."""

    http_method_names = ["post", "options"]

    def post(self, request, *args, **kwargs):
        key = _session_key_for(self.tournament)
        stash = request.session.get(key)
        if not stash:
            return self.fail("Import session expired; please re-upload your file.")

        if stash["overwrite_count"] and request.POST.get("confirm_overwrite") != "on":
            # The stash stays, so ticking the box and retrying works.
            return render(
                request,
                "referee/import_preview.html",
                _preview_context(
                    self,
                    stash["preview_rows"],
                    stash["summary"],
                    confirm_error="Please confirm the overwrite before importing.",
                ),
            )

        # Popped before any work: every outcome (success or failure) consumes the stash.
        request.session.pop(key)
        try:
            with transaction.atomic():
                self.apply(stash["rows"], set(stash["columns"]))
        except _ImportAborted as exc:
            return self.fail(f"Import aborted: {exc} No rows were committed.")
        except IntegrityError:
            return self.fail(
                "Import failed: a league, team or referee changed after the preview. "
                "No rows were committed. Please re-upload your file."
            )

        summary = stash["summary"]
        logger.info(
            "referee_import_confirm_success",
            extra={
                "tournament_id": self.tournament.pk,
                "actor_email": request.user.email,
                "create_count": summary["create"],
                "update_count": summary["update"],
            },
        )
        messages.success(
            request,
            f"Import complete: {summary['create']} created, {summary['update']} overwritten.",
        )
        return redirect(self.url("tournament:referee_list"))

    def apply(self, rows, columns):
        # Serialise concurrent confirms on this tournament, then re-check everything
        # that could have changed since the preview before writing a single row.
        Tournament.objects.select_for_update().get(pk=self.tournament.pk)
        updates = [row for row in rows if row["action"] == "update"]
        referees = {
            referee.pk: referee
            for referee in Referee.objects.select_for_update().filter(
                tournament=self.tournament, pk__in=[row["existing_pk"] for row in updates]
            )
        }
        problems = []
        for row in updates:
            referee = referees.get(row["existing_pk"])
            if referee is None:
                raise _ImportAborted(f"{_full_name(row['data'])} was deleted after the preview.")
            data = self.effective_data(referee, row["data"], columns)
            problems.extend(assignment_problems(referee, data))
        if problems:
            shown = "; ".join(problems[:_MAX_PROBLEMS_SHOWN])
            more = len(problems) - _MAX_PROBLEMS_SHOWN
            raise _ImportAborted(f"{shown}{f' (and {more} more)' if more > 0 else ''}.")

        creates = [row for row in rows if row["action"] == "create"]
        if creates:
            taken = {
                normalize_name(f"{first} {last}")
                for first, last in Referee.objects.filter(tournament=self.tournament).values_list(
                    "first_name", "last_name"
                )
            }
            for row in creates:
                if normalize_name(_full_name(row["data"])) in taken:
                    raise _ImportAborted(
                        f"{_full_name(row['data'])} was added after the preview. "
                        "Please re-upload so it is treated as an overwrite."
                    )

        for row in rows:
            data = row["data"]
            referee = referees[row["existing_pk"]] if row["action"] == "update" else None
            if referee is None:
                referee = Referee(tournament=self.tournament)
            # An overwrite keeps ``notes`` and ``user``; everything else comes from the file.
            referee.first_name = data["first_name"]
            referee.last_name = data["last_name"]
            is_new = referee.pk is None
            # A column the file lacks leaves that field as it is now, not as it was at preview.
            if is_new or "active" in columns:
                referee.active = data["active"]
            if is_new or "position" in columns:
                referee.position = data["position"]
            referee.save()
            self.replace_children(referee, data, columns, is_new=is_new)

    @staticmethod
    def effective_data(referee, data, columns):
        """``data`` with every absent column read from the locked referee, as it is now."""
        current = {
            "active": referee.active,
            "position": referee.position,
            "league_ids": list(referee.league_eligibilities.values_list("league_id", flat=True)),
            "windows": [
                [start.isoformat(), end.isoformat()]
                for start, end in referee.availability.values_list("starts_at", "ends_at")
            ],
            "conflict_team_ids": list(referee.conflicts.values_list("team_id", flat=True)),
        }
        return {
            **data,
            **{key: value for key, value in current.items() if _COLUMN_OF[key] not in columns},
        }

    @staticmethod
    def replace_children(referee, data, columns, *, is_new):
        if is_new or "eligible_leagues" in columns:
            referee.league_eligibilities.all().delete()
            for league_id in data["league_ids"]:
                RefereeLeagueEligibility.objects.create(referee=referee, league_id=league_id)
        if is_new or "available_windows" in columns:
            referee.availability.all().delete()
            for start, end in data["windows"]:
                RefereeAvailability.objects.create(
                    referee=referee,
                    starts_at=datetime.datetime.fromisoformat(start),
                    ends_at=datetime.datetime.fromisoformat(end),
                )
        if is_new or "cannot_host" in columns:
            referee.conflicts.all().delete()
            for team_id in data["conflict_team_ids"]:
                RefereeTeamConflict.objects.create(referee=referee, team_id=team_id)

    def fail(self, message):
        logger.warning(
            "referee_import_confirm_failed",
            extra={"tournament_id": self.tournament.pk, "actor_email": self.request.user.email},
        )
        messages.error(self.request, message)
        return redirect(self.url("tournament:referee_import"))
