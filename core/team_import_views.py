"""HTML class-based views for bulk team CSV import (issue #12).

Split off from :mod:`core.team_views` so the ~180 lines of upload +
confirm plumbing (session stash, transactional commit, per-row error
reporting) live next to their own test module instead of crowding the
CRUD file. All mutating views use ``HostRequiredMixin``; every view
composes ``_LeagueScopedMixin`` to resolve ``self.get_league()`` from
the ``<abbrev>`` URL kwarg.
"""

import logging
from datetime import UTC, datetime

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.shortcuts import redirect, render
from django.views import View
from django.views.generic.edit import FormView

from core.csv_import import parse_teams_csv
from core.forms import TeamImportUploadForm
from core.mixins import HostRequiredMixin, _LeagueScopedMixin
from core.models import League, Team
from core.tournament_views import _nav_items

logger = logging.getLogger(__name__)

TEAM_IMPORT_SESSION_KEY = "team_import:{league_pk}"


def _session_key_for(league):
    return TEAM_IMPORT_SESSION_KEY.format(league_pk=league.pk)


class TeamImportUploadView(HostRequiredMixin, _LeagueScopedMixin, FormView):
    """Upload a CSV and render the preview. Host-only.

    POST parses the file with core.csv_import.parse_teams_csv.
    On whole-file errors -> re-render upload form; no stash.
    On row errors (but clean file) -> render preview with errors, no
    Confirm button, no stash (host must re-upload a fixed file).
    On fully valid import -> stash parsed payload in session under
    the per-league key and render preview with Confirm button.
    """

    form_class = TeamImportUploadForm
    template_name = "team/import_upload.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["nav_items"] = _nav_items(self.tournament)
        return ctx

    def form_invalid(self, form):
        # Form-level error (size cap, missing file) - re-render upload page.
        return self.render_to_response(self.get_context_data(form=form))

    def form_valid(self, form):
        uploaded = form.cleaned_data["csv_file"]
        parsed = parse_teams_csv(uploaded, self.get_league())

        if parsed.file_errors:
            # Re-render upload form with whole-file errors; no stash.
            return self.render_to_response(
                {
                    **self.get_context_data(form=form),
                    "file_errors": parsed.file_errors,
                }
            )

        has_errors = any(r.action == "error" for r in parsed.rows)
        if not has_errors:
            # Stash the payload for the confirm view.
            self.request.session[_session_key_for(self.get_league())] = {
                "league_pk": self.get_league().pk,
                "uploaded_at": datetime.now(UTC).isoformat(),
                "rows": [
                    {
                        "row_number": r.row_number,
                        "action": r.action,
                        "data": r.data,
                        "existing_pk": r.existing_pk,
                    }
                    for r in parsed.rows
                    if r.action in ("create", "update")
                ],
                "summary": parsed.summary,
            }

        # Preview renders from a different template than the upload page.
        # Use the generic render shortcut explicitly rather than
        # render_to_response (which would pick template_name).
        return render(
            self.request,
            "team/import_preview.html",
            {
                "tournament": self.tournament,
                "league": self.get_league(),
                "nav_items": _nav_items(self.tournament),
                "rows": parsed.rows,
                "summary": parsed.summary,
                "has_errors": has_errors,
            },
        )


class TeamImportConfirmView(HostRequiredMixin, _LeagueScopedMixin, View):
    """Commit a stashed team import.

    POST-only. Reads the stashed payload from
    session["team_import:<league.pk>"], locks the league row, and
    applies creates + sparse updates inside transaction.atomic().
    On any IntegrityError, ValidationError, or missing-pk error,
    rolls back and redirects to the upload page with a flash
    message naming the failing row.
    """

    http_method_names = ["post", "options"]

    def post(self, request, *args, **kwargs):
        league = self.get_league()
        session_key = _session_key_for(league)
        stash = request.session.get(session_key)
        if not stash:
            logger.info(
                "team_import_confirm_expired_stash",
                extra={
                    "league_id": league.pk,
                    "actor_email": request.user.email,
                },
            )
            messages.error(
                request,
                "Import session expired; please re-upload your CSV.",
            )
            return redirect(
                "tournament:team_import",
                slug=self.tournament.slug,
                abbrev=league.abbrev,
            )

        current_row: dict | None = None
        try:
            with transaction.atomic():
                # Lock the league row to serialise concurrent IMPORT
                # confirms on the same league; manual team create/update
                # rely on the row-level unique constraints for race
                # safety (they only catch IntegrityError).
                League.objects.select_for_update().filter(pk=league.pk).get()

                for row in stash["rows"]:
                    current_row = row
                    data = row["data"]
                    if row["action"] == "create":
                        team = Team(league=league, **data)
                        team.full_clean()
                        team.save()
                    elif row["action"] == "update":
                        try:
                            team = Team.objects.select_for_update().get(
                                pk=row["existing_pk"], league=league
                            )
                        except Team.DoesNotExist as exc:
                            raise _ImportRowError(
                                row_number=row["row_number"],
                                name=data.get("name", ""),
                                reason="team was deleted after preview",
                            ) from exc
                        # Sparse update: blank cell = leave alone.
                        for field_name, value in data.items():
                            if value in (None, ""):
                                continue
                            setattr(team, field_name, value)
                        team.full_clean()
                        team.save()
        except _ImportRowError as exc:
            request.session.pop(session_key, None)
            logger.warning(
                "team_import_confirm_row_error",
                extra={
                    "league_id": league.pk,
                    "actor_email": request.user.email,
                    "row_number": exc.row_number,
                    "team_name": exc.name,
                    "reason": exc.reason,
                },
            )
            messages.error(
                request,
                f"Import failed at row {exc.row_number} (team {exc.name!r}): {exc.reason}.",
            )
            return redirect(
                "tournament:team_import",
                slug=self.tournament.slug,
                abbrev=league.abbrev,
            )
        except (IntegrityError, ValidationError) as exc:
            request.session.pop(session_key, None)
            if current_row is not None:
                row_info = (
                    f" at row {current_row['row_number']} "
                    f"(team {current_row['data'].get('name', '')!r})"
                )
            else:
                row_info = ""
            # Map known exceptions to stable user-facing reasons so we
            # don't leak raw DB constraint text or ValidationError dicts
            # into the flash. Django's full_clean() surfaces uniqueness
            # violations as ValidationError with messages containing
            # "Constraint ... is violated" (or the SQLite-shape "UNIQUE
            # constraint failed"); treat those as duplicate/constraint
            # collisions to match IntegrityError's user-facing wording.
            duplicate_reason = "a duplicate name or start number, or another constraint collision"
            if isinstance(exc, IntegrityError):
                reason = duplicate_reason
                reason_category = "duplicate_constraint"
            else:
                raw_messages = list(getattr(exc, "messages", None) or [])
                if any(
                    "Constraint" in m or "UNIQUE constraint" in m or "unique" in m
                    for m in raw_messages
                ):
                    reason = duplicate_reason
                    reason_category = "duplicate_constraint"
                elif raw_messages:
                    reason = "; ".join(raw_messages[:3])
                    reason_category = "validation"
                else:
                    reason = "invalid row data"
                    reason_category = "other"
            logger.warning(
                "team_import_confirm_collision",
                extra={
                    "league_id": league.pk,
                    "actor_email": request.user.email,
                    "row_number": current_row.get("row_number") if current_row else None,
                    "reason_category": reason_category,
                },
            )
            messages.error(
                request,
                f"Import failed{row_info}: {reason}. "
                "No rows were committed. Please re-upload your CSV.",
            )
            return redirect(
                "tournament:team_import",
                slug=self.tournament.slug,
                abbrev=league.abbrev,
            )

        # Success — clear stash and redirect to team list with summary.
        summary = stash["summary"]
        request.session.pop(session_key, None)
        logger.info(
            "team_import_confirm_success",
            extra={
                "league_id": league.pk,
                "tournament_slug": self.tournament.slug,
                "actor_email": request.user.email,
                "create_count": summary["create"],
                "update_count": summary["update"],
            },
        )
        messages.success(
            request,
            f"Import complete: {summary['create']} created, {summary['update']} updated.",
        )
        return redirect(
            "tournament:team_list",
            slug=self.tournament.slug,
            abbrev=league.abbrev,
        )


class _ImportRowError(Exception):
    """Signals a row-specific commit failure so the outer handler can
    render a per-row error message. Kept at module level (not nested
    inside the view) so tests can import it if needed.
    """

    def __init__(self, *, row_number: int, name: str, reason: str):
        super().__init__(f"row {row_number}: {reason}")
        self.row_number = row_number
        self.name = name
        self.reason = reason
