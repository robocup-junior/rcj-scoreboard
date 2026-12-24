"""Bulk team CSV import: upload + preview, then a transactional confirm. Needs ``league.configure``."""

import csv
import io
import logging
import uuid

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.utils.http import content_disposition_header
from django.views import View
from django.views.generic import TemplateView
from django.views.generic.edit import FormView

from core.activity.audit import import_context
from core.archive import lock_tournament
from core.forms.team import CsvUploadForm
from core.mixins import CapabilityRequiredMixin, LeagueScopedMixin
from core.models import League, Team
from core.roles import Cap
from core.teams.contacts import (
    apply_decisions,
    contact_fields,
    decision_labels,
    import_decisions,
    legacy_contacts,
)
from core.teams.csv_import import COLUMNS, parse_teams_csv
from core.web.crud import FormPageMixin
from soccer.referees.assignments import (
    ImportNeedsConfirmation,
    affiliation_conflicts_if,
    conflicted_assignments,
    settle_affiliation_conflicts,
)
from soccer.referees.conflict_alerts import notify_new_conflicts

logger = logging.getLogger(__name__)

DUPLICATE_REASON = "a duplicate name or start number, or another constraint collision"


def _session_key_for(league):
    return f"team_import:{league.pk}"


# Previews cleanly in any league: contact lines under a team row, a team without contacts
# (keeps its contacts on update) and the legacy mentor columns.
_EXAMPLE_ROWS = [
    {
        "name": "Robo Wölfe",
        "seed": "1",
        "start_number": "1",
        "organizations": "Gymnasium Nord; Robo Club Berlin",
        "regions": "Germany; Austria",
        "contact_kind": "mentor",
        "contact_name": "Jürgen Müller",
        "contact_email": "juergen.mueller@example.org",
        "contact_discord": "juergen.m",
        "contact_phone": "+49 151 2345678",
        "contact_consent": "yes",
        "contact_keep": "no",
    },
    {
        "contact_kind": "member",
        "contact_name": "Lena Schäfer",
        "contact_email": "lena.schaefer@example.org",
    },
    {
        "contact_kind": "member",
        "contact_name": "Jonas Weiß",
        "contact_email": "jonas.weiss@example.org",
    },
    {
        "name": "Žilina Bots",
        "seed": "2",
        "start_number": "2",
        "organizations": "Gymnázium Žilina",
        "regions": "Slovakia",
    },
    {
        "name": "Sakura Robotics",
        "mentor_name": "Yuki Tanaka",
        "mentor_email": "yuki.tanaka@example.org",
    },
]


# The smallest useful file: a name, and optionally a school or club and a contact.
MINIMAL_COLUMNS = ("name", "organizations", "contact_kind", "contact_name", "contact_email")
MINIMAL_ROWS = [
    {
        "name": "Robo Wölfe",
        "organizations": "Gymnasium Nord",
        "contact_kind": "mentor",
        "contact_name": "Jürgen Müller",
        "contact_email": "juergen.mueller@example.org",
    },
    {"name": "Žilina Bots", "organizations": "Gymnázium Žilina"},
]


def example_csv(columns, rows) -> str:
    out = io.StringIO()
    writer = csv.DictWriter(out, columns, restval="", lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue()


class TeamImportTemplateView(CapabilityRequiredMixin, LeagueScopedMixin, View):
    """The example file, with the parser's own header so it uploads unchanged."""

    http_method_names = ["get", "head", "options"]
    required_caps = Cap.LEAGUE_CONFIGURE

    def get(self, request, *args, **kwargs):
        out = io.StringIO()
        # The BOM makes Excel read the file as UTF-8; the parser strips it again.
        out.write("\ufeff")
        writer = csv.DictWriter(out, COLUMNS, restval="")
        writer.writeheader()
        writer.writerows(_EXAMPLE_ROWS)
        response = HttpResponse(out.getvalue(), content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = content_disposition_header(
            as_attachment=True, filename=f"teams-{self.league.abbrev}-example.csv"
        )
        return response


class TeamImportExampleView(CapabilityRequiredMixin, LeagueScopedMixin, TemplateView):
    """The example file as text on a page, with a copy button, for hosts who cannot or would
    rather not download it (the setup wizard's Teams step links here)."""

    required_caps = Cap.LEAGUE_CONFIGURE
    template_name = "team/import_example.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["example_csv"] = example_csv(MINIMAL_COLUMNS, MINIMAL_ROWS)
        ctx["full_example_csv"] = example_csv(COLUMNS, _EXAMPLE_ROWS)
        return ctx


class TeamImportUploadView(FormPageMixin, CapabilityRequiredMixin, LeagueScopedMixin, FormView):
    """Whole-file errors re-render the upload form; otherwise show the preview.

    Only a preview without row errors is stashed in the session for confirm.
    """

    required_caps = Cap.LEAGUE_CONFIGURE

    form_class = CsvUploadForm
    template_name = "team/import_upload.html"
    submit_label = "Upload and preview"

    def get_form_title(self):
        return f"Import teams — {self.league.name}"

    def get_cancel_url(self):
        return self.url("tournament:team_list")

    def form_valid(self, form):
        # A stash from an earlier upload must never outlive a newer, failing one: the old
        # Confirm button would import the old file.
        self.request.session.pop(_session_key_for(self.league), None)
        parsed = parse_teams_csv(form.cleaned_data["csv_file"], self.league)
        if parsed.file_errors:
            return self.render_to_response(
                self.get_context_data(form=form, file_errors=parsed.file_errors), status=400
            )

        has_errors = any(row.action == "error" for row in parsed.rows)
        _add_decisions(self.league, parsed.rows)
        # New organizations or regions can put assigned referees in conflict with the team.
        affiliation_conflicts = (
            []
            if has_errors
            else affiliation_conflicts_if(
                self.tournament.pk,
                lambda: _write_affiliations(self.league, parsed.rows),
                team_ids=[row.existing_pk for row in parsed.rows if row.existing_pk],
            )
        )
        preview_id = None
        if not has_errors:
            # Bound to this preview: a confirm from an older tab carries another id.
            preview_id = uuid.uuid4().hex
            self.request.session[_session_key_for(self.league)] = {
                "preview_id": preview_id,
                "rows": [
                    {
                        "row_number": row.row_number,
                        "action": row.action,
                        "data": row.data,
                        "existing_pk": row.existing_pk,
                        "decisions": row.decisions,
                    }
                    for row in parsed.rows
                    if row.action in ("create", "update")
                ],
                "summary": parsed.summary,
            }
        return render(
            self.request,
            "team/import_preview.html",
            {
                **self.scope_context(),
                "rows": parsed.rows,
                "summary": parsed.summary,
                "has_errors": has_errors,
                "preview_id": preview_id,
                "consent_losses": sum(len(row.decisions) for row in parsed.rows),
                # The decision pick lists sit in the table, outside the confirm form.
                "confirm_form_attrs": {"form": "import-confirm-form"},
                "file_warnings": parsed.file_warnings,
                "affiliation_conflicts": affiliation_conflicts,
                "replace_confirm": describe_updates(parsed.rows, self.league),
            },
        )


def _add_decisions(league, rows) -> None:
    """Per update row with a contact list: the stored contacts that lose consent (V7-10)."""
    for row in rows:
        contacts = row.data.get("contacts")
        if row.action != "update" or contacts is None or not row.existing_pk:
            continue
        stored = list(
            Team.objects.get(pk=row.existing_pk, league=league).contacts.values(
                "email", "name", "consent_at"
            )
        )
        row.decisions = import_decisions(stored, contacts)
        for decision in row.decisions:
            decision["options"] = [
                {"value": choice, "label": label}
                for choice, label in decision_labels(decision).items()
            ]


def _write_affiliations(league, rows) -> None:
    """The organization and region cells of the update rows, as the confirm would save them."""
    for row in rows:
        if row.action != "update":
            continue
        values = {k: row.data[k] for k in ("organizations", "regions") if row.data.get(k)}
        if not values:  # a blank cell leaves the team alone
            continue
        team = Team.objects.get(pk=row.existing_pk, league=league)
        for field_name, value in values.items():
            setattr(team, field_name, value)
        team.save()


_DIFF_FIELDS = (
    ("start_number", "start number"),
    ("seed", "seed"),
    ("organizations", "school"),
    ("regions", "region"),
    ("mentor_name", "mentor name"),
    ("mentor_email", "mentor email"),
)
_MAX_NAMED = 8


def _show(value) -> str:
    if isinstance(value, (list, tuple)):
        value = "; ".join(str(v) for v in value)
    return str(value) if value not in (None, "") else "empty"


def describe_updates(rows, league) -> dict:
    """What a confirmed import would overwrite on existing teams, in plain words.

    A blank cell leaves a field alone, so only fields with a filled cell that differs are
    listed. Sets ``row.change_note`` on each update row; returns the text for the confirm panel.
    """
    update_rows = [r for r in rows if r.action == "update" and r.existing_pk]
    teams = Team.objects.in_bulk([r.existing_pk for r in update_rows])
    notes = []
    for row in update_rows:
        team = teams.get(row.existing_pk)
        if team is None:
            continue
        changes = []
        for field, label in _DIFF_FIELDS:
            new = row.data.get(field)
            if new in (None, "", [], ()):
                continue
            old = getattr(team, field, None)
            if _show(old) != _show(new):
                changes.append(f"{label} {_show(old)} to {_show(new)}")
        contacts = row.data.get("contacts")
        if contacts is not None:
            old_n = team.contacts.count()
            changes.append(f"contacts: {old_n} replaced by {len(contacts)}")
        row.change_note = "; ".join(changes) if changes else "nothing changes"
        notes.append(f"{team.name} ({row.change_note})")
    created = [r.data.get("name", "") for r in rows if r.action == "create"]
    shown = notes[:_MAX_NAMED]
    more = len(notes) - len(shown)
    if notes:
        replaces = f"{len(notes)} existing team{'s' if len(notes) != 1 else ''}: " + ", ".join(
            shown
        )
        if more > 0:
            replaces += f", and {more} more"
    else:
        replaces = "nothing: every row is a new team"
    if created:
        by = f"the values from your file, plus {len(created)} new team{'s' if len(created) != 1 else ''} added"
    else:
        by = "the values from your file; blank cells leave the current value alone"
    return {"replaces": replaces, "by": by}


def failure_reason(exc, duplicate_reason: str = DUPLICATE_REASON) -> str:
    """A stable user-facing reason; raw DB constraint text never reaches the flash."""
    if isinstance(exc, IntegrityError):
        return duplicate_reason
    raw_messages = exc.messages
    if any("Constraint" in m or "UNIQUE constraint" in m or "unique" in m for m in raw_messages):
        return duplicate_reason
    return "; ".join(raw_messages[:3]) or "invalid row data"


def _where(row) -> str:
    if row is None:
        return ""
    return f" at row {row['row_number']} (team {row['data'].get('name', '')!r})"


class TeamImportConfirmView(CapabilityRequiredMixin, LeagueScopedMixin, View):
    """Apply the stashed creates + sparse updates atomically; any failure rolls back."""

    http_method_names = ["post", "options"]
    required_caps = Cap.LEAGUE_CONFIGURE

    def post(self, request, *args, **kwargs):
        key = _session_key_for(self.league)
        stash = request.session.get(key)
        if not stash:
            return self.fail("Import session expired; please re-upload your CSV.")
        if request.POST.get("preview_id") != stash.get("preview_id"):
            # Another tab uploaded a newer file; keep its stash so that preview still works.
            return self.fail(
                "This preview is out of date because a newer file was uploaded. "
                "Confirm the latest preview instead."
            )
        # Popped before any work: every other outcome (success or failure) consumes the stash.
        request.session.pop(key)

        row = None
        try:
            with import_context("team_csv"), transaction.atomic():
                # Tournament first, re-checking the archive (#213); then serialise
                # concurrent confirms on the same league.
                lock_tournament(self.tournament.pk)
                League.objects.select_for_update().get(pk=self.league.pk)
                before = conflicted_assignments(tournament_id=self.tournament.pk, lock=True)
                self.free_start_numbers(stash["rows"])
                for row in stash["rows"]:
                    self.apply_row(row)
                # Referees assigned to a team the file now puts in conflict with them are
                # unassigned, only when the host ticked the box in the preview.
                settle_affiliation_conflicts(
                    before,
                    tournament_id=self.tournament.pk,
                    confirm_all=request.POST.get("confirm_unassign") == "on",
                )
        except ImportNeedsConfirmation as exc:
            return self.fail(
                f"Import refused: {exc} Upload the file again and tick the box to unassign "
                "them. No rows were committed."
            )
        except Team.DoesNotExist:
            return self.fail(f"Import failed{_where(row)}: team was deleted after preview.")
        except (IntegrityError, ValidationError) as exc:
            return self.fail(
                f"Import failed{_where(row)}: {failure_reason(exc)}. "
                "No rows were committed. Please re-upload your CSV."
            )

        # New affiliations can leave confirmed-away conflicts standing: tell the committee.
        notify_new_conflicts(self.tournament)
        summary = stash["summary"]
        logger.info(
            "team_import_confirm_success",
            extra={
                "league_id": self.league.pk,
                "actor_email": request.user.email,
                "create_count": summary["create"],
                "update_count": summary["update"],
            },
        )
        messages.success(
            request,
            f"Import complete: {summary['create']} created, {summary['update']} updated.",
        )
        return redirect(self.url("tournament:team_list"))

    def free_start_numbers(self, rows):
        """Take their start number from the teams that get another one while a different row of
        the file wants theirs (two teams that swap): each number is unique in the league at
        every write, so the rows could not be saved one after the other."""
        wanted = {
            row["data"]["start_number"]: row["existing_pk"]
            for row in rows
            if row["data"].get("start_number") is not None
        }
        moving = set(wanted.values()) - {None}
        for team in Team.objects.select_for_update().filter(
            league=self.league, pk__in=moving, start_number__in=wanted
        ):
            if wanted[team.start_number] != team.pk:
                team.start_number = None
                team.save(update_fields=["start_number"])

    def apply_row(self, row):
        data = row["data"].copy()
        contacts = data.pop("contacts", None)
        if row["action"] == "create":
            team = Team(league=self.league, **data)
        else:
            team = Team.objects.select_for_update().get(pk=row["existing_pk"], league=self.league)
            for field_name, value in data.items():
                if field_name == "members":
                    continue  # preserved historical text, no longer editable
                if value not in (None, ""):  # sparse update: blank cell = leave alone
                    setattr(team, field_name, value)
        team.full_clean()
        team.save()
        carried = {}
        keep = set()
        if contacts is not None:
            # Blank messaging/consent cells keep what a contact already had (#384).
            carried = {
                c["email"]: c
                for c in team.contacts.values(
                    "email",
                    "name",
                    "discord_handle",
                    "phone",
                    "consent_at",
                    "consent_by_id",
                    "consent_source",
                    "keep_after_archive",
                    "kind",
                )
            }
            chosen = [
                self.request.POST.get(f"decision-{row['row_number']}-{n}", "replace")
                for n, _ in enumerate(row.get("decisions", []))
            ]
            contacts, carried, keep = apply_decisions(
                contacts, carried, row.get("decisions", []), chosen
            )
            team.contacts.exclude(email__in=keep).delete()
        else:
            contacts = legacy_contacts(
                data.get("mentor_email", ""), data.get("mentor_name", ""), data.get("members", "")
            )
        for contact in contacts:
            email = contact["email"]
            if email in keep:
                continue
            # Legacy columns add addresses without overwriting contact details
            # that a host already edited in the structured form.
            team.contacts.get_or_create(
                email=email,
                defaults=contact_fields(contact, carried.get(email), self.request.user),
            )

    def fail(self, message):
        logger.warning(
            "team_import_confirm_failed",
            extra={"league_id": self.league.pk, "actor_email": self.request.user.email},
        )
        messages.error(self.request, message)
        return redirect(self.url("tournament:team_import"))
