"""The referee CSV / JSON import, gated like the rest of the referee roster: ``referees.manage``
in soccer."""

import datetime
import zoneinfo

from django.contrib import messages
from django.shortcuts import redirect

from core.affiliation import region_name
from core.forms.csv_import import RefereeImportUploadForm
from core.importing import Unconfirmed
from core.mixins import CapabilityRequiredMixin
from core.models import League, Team
from core.people.availability import format_window
from core.people.default_roles import role_ticks, send_outbox
from core.roles import Cap, Sport
from core.web.csv_import import (
    ImportConfirmView,
    ImportSource,
    ImportTemplateView,
    ImportUploadView,
)
from soccer.referees.affiliation_import import new_conflicts
from soccer.referees.csv_apply import RefereeWriter
from soccer.referees.csv_import import csv_template, full_name, parse_referee_file
from soccer.referees.windows import windows_from_iso

# ``ParsedRow.diff`` keys, in the words the upload guide uses.
_DIFF_LABELS = {
    "name": "name",
    "active": "active",
    "experience": "experience",
    "past_events": "past tournaments",
    "organizations": "organizations",
    "regions": "regions",
    "eligible_leagues": "leagues",
    "available_windows": "available",
    "cannot_host": "can't referee",
    "login_email": "sign-in email",
    "notify_consent": "schedule emails",
}
# ``ParsedRow.errors`` keys: the file's columns plus the row-level checks.
_ERROR_LABELS = {
    "first_name": "First name",
    "last_name": "Last name",
    "active": "Active",
    "experience": "Experience",
    "past_events": "Past tournaments",
    "organizations": "Organizations",
    "regions": "Regions",
    "eligible_leagues": "Leagues",
    "available_windows": "Available",
    "cannot_host": "Can't referee",
    "login_email": "Sign-in email",
    "notify_consent": "Notify consent",
    "name": "Name",
    "assignments": "Match assignments",
    "unassign": "Unassigned",
    "replaced_windows": "Availability replaced",
    "__all__": "Row",
}


def _display_rows(rows, tournament) -> list[dict]:
    """JSON-safe preview rows: league codes, team names and windows already spelled out."""
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    leagues = dict(League.objects.filter(tournament=tournament).values_list("pk", "abbrev"))
    teams = dict(Team.objects.filter(league__tournament=tournament).values_list("pk", "name"))
    display = []
    for row in rows:
        data, diff = row.data, row.diff
        past_events_change = diff.get("past_events", "")
        display.append(
            {
                "row_number": row.row_number,
                "action": row.action,
                "name": full_name(data),
                "leagues": [leagues.get(pk, f"#{pk}") for pk in data.get("league_ids", [])],
                "windows": [
                    format_window(start, end, tz)
                    for start, end in windows_from_iso(data.get("windows", []))
                ],
                "teams": [teams.get(pk, f"#{pk}") for pk in data.get("conflict_team_ids", [])],
                # ``None`` when the row could not be read that far; an overwrite also
                # carries "before → after" when the file changes the value.
                "active": data.get("active"),
                "active_change": diff.get("active", ""),
                "experience": data.get("experience"),
                "experience_change": diff.get("experience", ""),
                "past_events": data.get("past_events"),
                "past_events_change": past_events_change,
                # The file would replace a number already stored: ask which one to take.
                "past_events_ask": bool(past_events_change)
                and not past_events_change.startswith("(none)"),
                "organizations": data.get("organizations") or [],
                "organizations_change": diff.get("organizations", ""),
                "regions": [region_name(code) for code in data.get("regions") or []],
                "regions_change": diff.get("regions", ""),
                "errors": [(_ERROR_LABELS.get(key, key), text) for key, text in row.errors.items()],
                "warnings": [
                    (_ERROR_LABELS.get(key, key), text) for key, text in row.warnings.items()
                ],
                "changes": [(_DIFF_LABELS[key], text) for key, text in diff.items()],
            }
        )
    return display


class _RefereeImport(CapabilityRequiredMixin, ImportSource):
    required_caps = Cap.REFEREES_MANAGE
    capability_sport = Sport.SOCCER
    area = "referee"
    list_route = "tournament:referee_list"

    def template_file(self):
        return f"referees-{self.tournament.slug}.csv", csv_template(self.tournament)

    def parse(self, upload):
        return parse_referee_file(upload, upload.name, self.tournament)

    def preview(self, parsed):
        updates = [row for row in parsed.rows if row.action == "update"]
        # The upcoming matches the file's new "can't referee" teams take a referee off.
        team_conflicts = [
            {"referee": full_name(row.data), **line}
            for row in updates
            for line in row.data.get("unassign_matches", [])
        ]
        affiliation_conflicts = []
        if parsed.summary["error"]:
            team_conflicts = []
        else:
            affiliation_conflicts = new_conflicts(updates, self.tournament.referees)
        return {
            "rows": _display_rows(parsed.rows, self.tournament),
            "timezone": self.tournament.timezone,
            "warned_count": sum(1 for row in parsed.rows if row.warnings),
            "inactive_count": sum(
                1
                for row in parsed.rows
                if row.action in ("create", "update") and row.data["active"] is False
            ),
            "team_conflicts": team_conflicts,
            "affiliation_conflicts": affiliation_conflicts,
            # One tick unassigns both kinds.
            "unassign_count": len(team_conflicts) + len(affiliation_conflicts),
            # A blank sign-in email would unlink these accounts: asks for a tick.
            "unlinks": [full_name(row.data) for row in updates if row.data.get("unlinks_account")],
        }

    def render_preview(self, stash, **context):
        post = self.request.POST
        # The roles a row's sign-in email grants once it links (default: all but host).
        ticked = post.getlist("grant_roles") if post.get("grant_roles_shown") else None
        ticks = role_ticks(self.tournament, self.request.user, ticked=ticked)
        return super().render_preview(stash, role_ticks=ticks, **context)

    def check_ticks(self, stash):
        post = self.request.POST
        if stash["summary"]["update"] and post.get("confirm_overwrite") != "on":
            raise Unconfirmed("Please confirm the overwrite before importing.")
        if stash["context"]["unassign_count"] and post.get("confirm_unassign") != "on":
            raise Unconfirmed("Please confirm the unassignments before importing.")

    def writer(self, stash):
        return RefereeWriter(
            self.request,
            self.tournament,
            columns=stash["columns"],
            timezone=stash["context"]["timezone"],
        )

    def committed(self, writer):
        send_outbox(writer.outbox)


class RefereeImportTemplateView(_RefereeImport, ImportTemplateView):
    pass


class RefereeImportUploadView(_RefereeImport, ImportUploadView):
    form_class = RefereeImportUploadForm
    submit_label = "Preview import"

    def get_form_title(self):
        return "Import referees"

    def get_context_data(self, **kwargs):
        day = self.tournament.start_date
        next_day = day + datetime.timedelta(days=1)
        return super().get_context_data(
            overnight_example=f"{day:%Y-%m-%d} 20:00 - {next_day:%Y-%m-%d} 00:00", **kwargs
        )


class RefereeImportConfirmView(_RefereeImport, ImportConfirmView):
    def expired(self):
        # Usually Back + Import after a confirm that already went through, so not an error.
        messages.info(
            self.request,
            "Nothing to import — this file was already imported or the preview expired.",
        )
        return redirect(self.url("tournament:referee_import"))
