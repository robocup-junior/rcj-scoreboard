"""The volunteer CSV import: its template, the upload with a preview, and the confirm that saves it.

Organizers only. Only a preview without row errors is kept in the session for the confirm."""

import logging
import secrets
import uuid

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.utils.http import content_disposition_header
from django.views import View
from django.views.generic.edit import FormView

from core.activity.audit import import_context
from core.archive import lock_tournament
from core.forms.team import CsvUploadForm
from core.models import Person, Role
from core.people.csv_import import (
    CSV_TEMPLATE_HEADER,
    csv_template,
    needs_staff_confirmation,
    new_role_specs,
    parse_volunteers_csv,
    spec_key,
)
from core.people.default_roles import default_keys_given_by, may_move_account
from core.people.role_tokens import assign_roles, grant_staff_defaults, role_names
from core.people.service import builtin_role_names, grantable_keys
from core.roles import ROLES
from core.teams.csv_import import MAX_ROWS
from core.views.people import _notify, _PeopleManagerMixin
from core.views.team_import import failure_reason
from core.web.crud import FormPageMixin

logger = logging.getLogger(__name__)

DUPLICATE_REASON = "a duplicate email or another constraint collision"


def _session_key_for(tournament) -> str:
    return f"volunteer_import:{tournament.pk}"


class PeopleImportTemplateView(_PeopleManagerMixin, View):
    """The exact file the upload page expects, with one filled-in example row."""

    http_method_names = ["get", "head", "options"]

    def get(self, request, *args, **kwargs):
        response = HttpResponse(csv_template(self.tournament), content_type="text/csv")
        response["Content-Disposition"] = content_disposition_header(
            as_attachment=True, filename="volunteers-template.csv"
        )
        return response


class PeopleImportUploadView(FormPageMixin, _PeopleManagerMixin, FormView):
    """Whole-file errors re-render the upload form; otherwise show the preview.

    Only a preview without row errors is stashed in the session for confirm.
    """

    form_class = CsvUploadForm
    template_name = "people/import_upload.html"
    submit_label = "Upload and preview"

    def get_form_title(self):
        return "Import people"

    def get_cancel_url(self):
        return self.url("tournament:people")

    def get_context_data(self, **kwargs):
        return {
            **super().get_context_data(**kwargs),
            "csv_header": CSV_TEMPLATE_HEADER,
            "max_rows": MAX_ROWS,
        }

    def form_valid(self, form):
        # A stash from an earlier upload must never outlive a newer, failing one: the old
        # Confirm button would import the old file.
        self.request.session.pop(_session_key_for(self.tournament), None)
        default_keys = default_keys_given_by(self.tournament, self.request.user)
        parsed = parse_volunteers_csv(
            form.cleaned_data["csv_file"],
            self.tournament,
            grantable=grantable_keys(self.request.user, self.tournament),
            default_keys=default_keys,
        )
        if parsed.file_errors:
            return self.render_to_response(
                self.get_context_data(form=form, file_errors=parsed.file_errors)
            )

        has_errors = any(row.action == "error" for row in parsed.rows)
        preview_id = None
        people = [] if has_errors else self.people_who_get_roles(parsed.rows, default_keys)
        if not has_errors:
            # Bound to this preview: a confirm from an older tab carries another id.
            preview_id = uuid.uuid4().hex
            self.request.session[_session_key_for(self.tournament)] = {
                "preview_id": preview_id,
                "tournament_pk": self.tournament.pk,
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
            }
        return render(
            self.request,
            "people/import_preview.html",
            _preview_context(
                self,
                parsed.rows,
                parsed.summary,
                has_errors=has_errors,
                preview_id=preview_id,
                default_roles=[
                    {"key": key, "label": role_names(self.tournament)[key]} for key in default_keys
                ],
                people=people,
            ),
        )

    def people_who_get_roles(self, rows, default_keys) -> list[dict]:
        """New volunteers with an email who get a login account and a roles email on Confirm.

        That is every new volunteer with an email when the tournament has default roles, and
        otherwise the ones whose row names a staff role. Updated volunteers get neither.
        """
        wanted = [
            row
            for row in rows
            if row.action == "create"
            and row.data["email"]
            and (default_keys or any(spec["builtin"] for spec in row.data["assigned_role_specs"]))
        ]
        known = {
            email.lower()
            for email in get_user_model()
            .objects.filter(email__in={row.data["email"] for row in wanted})
            .values_list("email", flat=True)
        }
        return [
            {
                "name": f"{row.data['first_name']} {row.data['last_name']}".strip(),
                "email": row.data["email"],
                "has_account": row.data["email"].lower() in known,
            }
            for row in wanted
        ]


_VOLUNTEER_DIFF = (
    ("external_id", "ID"),
    ("first_name", "first name"),
    ("last_name", "last name"),
    ("email", "email"),
    ("gender", "gender"),
    ("age", "age"),
    ("country", "country"),
    ("english_proficiency", "English"),
    ("notes", "notes"),
    ("preferences", "preferences"),
)


def _row_attr(row, name):
    return row[name] if isinstance(row, dict) else getattr(row, name)


def volunteer_replace_text(rows, tournament) -> dict:
    """What Confirm overwrites on existing volunteers, with the values that replace them.

    A blank cell leaves a field alone, and assigned roles of existing volunteers are never
    touched, so only filled, different cells are listed. Rows may be parsed rows or the
    stashed dicts.
    """
    updates = [r for r in rows if _row_attr(r, "action") == "update"]
    pks = [_row_attr(r, "existing_pk") for r in updates]
    existing = Person.objects.in_bulk(pks)
    notes = []
    for row in updates:
        volunteer = existing.get(_row_attr(row, "existing_pk"))
        if volunteer is None:
            continue
        data = _row_attr(row, "data")
        changes = []
        for field_name, label in _VOLUNTEER_DIFF:
            new = data.get(field_name)
            if new in (None, ""):
                continue
            old = getattr(volunteer, field_name)
            if str(old) != str(new):
                changes.append(f"{label} {str(old) or 'empty'} to {new}")
        if data.get("past_tournaments"):
            changes.append(
                f"past tournaments replaced by the {len(data['past_tournaments'])} in the file"
            )
        if changes:
            notes.append(f"{volunteer.full_name} ({'; '.join(changes)})")
        else:
            notes.append(f"{volunteer.full_name} (no change)")
    created = sum(1 for r in rows if _row_attr(r, "action") == "create")
    if notes:
        shown = ", ".join(notes[:8])
        more = len(notes) - 8
        replaces = f"{len(notes)} existing volunteer{'s' if len(notes) != 1 else ''}: {shown}" + (
            f", and {more} more" if more > 0 else ""
        )
    else:
        replaces = "nothing: every row is a new volunteer"
    by = "the values from your file; blank cells and assigned roles are left as they are"
    if created:
        by += f"; {created} new volunteer{'s' if created != 1 else ''} added"
    return {"replaces": replaces, "by": by}


def _preview_context(view, rows, summary, *, has_errors=False, **extra) -> dict:
    return {
        "replace_confirm": volunteer_replace_text(rows, view.tournament)
        if not has_errors
        else None,
        **view.scope_context(),
        "rows": rows,
        "summary": summary,
        "has_errors": has_errors,
        "needs_staff_confirmation": needs_staff_confirmation(summary),
        **extra,
    }


class _Unconfirmed(Exception):
    """Rolls back an unticked confirm that grants staff roles the preview did not count.

    That happens when a grant is revoked or an account removed after the preview, or for
    a stash saved before the preview counted them. ``effects`` are the real counts.
    """

    def __init__(self, effects):
        super().__init__()
        self.effects = effects


def _where(row) -> str:
    if row is None:
        return ""
    name = f"{row['data'].get('first_name', '')} {row['data'].get('last_name', '')}".strip()
    return f" at row {row['row_number']} ({name!r})"


class PeopleImportConfirmView(_PeopleManagerMixin, View):
    """Apply the stashed creates + sparse updates atomically; any failure rolls back."""

    http_method_names = ["post", "options"]

    # Blank cells leave the stored value alone; lists are replaced only when non-empty.
    SCALAR_FIELDS = (
        "external_id",
        "first_name",
        "last_name",
        "email",
        "gender",
        "age",
        "country",
        "english_proficiency",
        "notes",
        "preferences",
    )

    def post(self, request, *args, **kwargs):
        key = _session_key_for(self.tournament)
        stash = request.session.get(key)
        if stash and any("past_tournaments" not in row["data"] for row in stash["rows"]):
            # Previewed before core migration 0026: its past tournaments are ids of rows that
            # are gone, so the file has to be uploaded again.
            stash = None
        ticked = request.POST.get("confirm_staff") == "on"
        if stash and not secrets.compare_digest(
            str(request.POST.get("preview_id", "")), str(stash.get("preview_id", ""))
        ):
            # Another tab uploaded a newer file: show that preview, keep its stash, and
            # import nothing from this older page.
            return self.ask_to_confirm(
                stash,
                stash["summary"],
                confirm_error="This preview is out of date because a newer file was "
                "uploaded. Check the latest preview below and confirm that one.",
            )
        # Keep the role selection separate from the staff-confirmation checkbox.
        self.default_keys = default_keys_given_by(self.tournament, request.user)
        if request.POST.get("default_roles_shown"):
            selected = set(request.POST.getlist("default_roles"))
            self.default_keys = [key for key in self.default_keys if key in selected]
        if stash and not ticked and needs_staff_confirmation(stash["summary"]):
            return self.ask_to_confirm(stash, stash["summary"], default_keys=self.default_keys)
        # Popped up front: every other outcome (success or failure) consumes the stash.
        request.session.pop(key, None)
        if not stash:
            return self.fail("Import session expired; please re-upload your CSV.")

        row = None
        self.created_roles = 0
        self.granted = []
        users = get_user_model().objects
        try:
            with import_context("volunteer_csv"), transaction.atomic():
                # The archive is re-checked on the locked tournament row (#213), before
                # anything else is read or written.
                lock_tournament(self.tournament.pk)
                accounts_before = users.count()
                self.role_pks = self.ensure_roles(stash["rows"])
                for row in stash["rows"]:
                    self.apply_row(row)
                # Staff grants need the tick; a referee role (a label, not a key) does not.
                grants = sum(len([k for k in keys if k in ROLES]) for _, keys in self.granted)
                if grants and not ticked:
                    new_accounts = users.count() - accounts_before
                    raise _Unconfirmed(
                        {"staff_grants": grants, "new_accounts": new_accounts, "emails": grants}
                    )
        except _Unconfirmed as unconfirmed:
            request.session[key] = stash
            return self.ask_to_confirm(
                stash,
                {**stash["summary"], **unconfirmed.effects},
                default_keys=self.default_keys,
            )
        except Person.DoesNotExist:
            return self.fail(f"Import failed{_where(row)}: volunteer was deleted after preview.")
        except (IntegrityError, ValidationError) as exc:
            return self.fail(
                f"Import failed{_where(row)}: {failure_reason(exc, DUPLICATE_REASON)}. "
                "No rows were committed. Please re-upload your CSV."
            )

        _notify(self.granted)
        summary = stash["summary"]
        logger.info(
            "volunteer_import_confirm_success",
            extra={
                "tournament_id": self.tournament.pk,
                "actor_email": request.user.email,
                "create_count": summary["create"],
                "update_count": summary["update"],
                "new_role_count": self.created_roles,
            },
        )
        # Counted here, not from the preview: a role the file invents may have been added
        # by hand between preview and confirm.
        role_note = f", {self.created_roles} new role(s) created" if self.created_roles else ""
        messages.success(
            request,
            f"Import complete: {summary['create']} created, "
            f"{summary['update']} updated{role_note}.",
        )
        return redirect(self.url("tournament:people"))

    def ask_to_confirm(self, stash, summary, confirm_error=None, *, default_keys=None):
        """The preview again, with the staff box; the stash stays so a ticked retry works."""
        return render(
            self.request,
            "people/import_preview.html",
            _preview_context(
                self,
                stash["rows"],
                summary,
                preview_id=stash.get("preview_id"),
                default_roles_shown=default_keys is not None,
                selected_default_roles=default_keys or [],
                confirm_error=confirm_error
                or "Tick the box to confirm the staff roles, accounts and emails before importing.",
            ),
            status=400,
        )

    def apply_row(self, row):
        data = row["data"]
        creating = row["action"] == "create"
        if creating:
            volunteer = Person(tournament=self.tournament)
        else:
            volunteer = Person.objects.select_for_update(no_key=True).get(
                pk=row["existing_pk"], tournament=self.tournament
            )
        if not creating:
            self.check_email_move(volunteer, data["email"])
        for field_name in self.SCALAR_FIELDS:
            value = data[field_name]
            if creating or value not in (None, ""):  # sparse update: blank cell = leave alone
                setattr(volunteer, field_name, value)
        if data["past_tournaments"]:
            volunteer.past_tournaments = data["past_tournaments"]
        volunteer.full_clean()
        volunteer.save()

        # Who actually works where is decided in the scoreboard, so a re-import of the
        # registration export never touches assignments a host already made.
        if creating and data["assigned_role_specs"]:
            keys = assign_roles(
                volunteer,
                {self.role_token(spec) for spec in data["assigned_role_specs"]},
                by=self.request.user,
            )
            self.granted.append((volunteer, keys))
        # New people get the tournament's default roles too (#413), on top of the file's.
        # Best effort: no email, or an account that cannot hold roles, just gets none.
        if creating and volunteer.email:
            keys = grant_staff_defaults(
                volunteer,
                self.default_keys,
                by=self.request.user,
            )
            if keys:
                previous = next((g for g in self.granted if g[0] is volunteer), None)
                if previous is not None:
                    previous[1].extend(keys)
                else:
                    self.granted.append((volunteer, keys))

    def check_email_move(self, person, email) -> None:
        """A new e-mail moves the person's sign-in to another account: only for whoever could
        give every role they hold (``core.people.default_roles.may_move_account``, Ruling AA)."""
        if (
            email
            and email.lower() != (person.email or "").lower()
            and not may_move_account(self.request.user, person)
        ):
            raise ValidationError(
                f"{person.full_name} holds roles you cannot give, so only an organizer can "
                "change their email"
            )

    def ensure_roles(self, rows) -> dict[tuple, int]:
        """Custom roles named in the file but missing here are created, not rejected.

        ``get_or_create`` because two previews can race on the same new role name; never a
        role carrying a permission set, nor a role named like a built-in one, in a league or not
        (the parser resolves or refuses those names; a built-in renamed since the preview is
        refused here).
        """
        pks = {}
        sports = dict(self.tournament.leagues.values_list("pk", "league_type"))
        builtin_names = builtin_role_names(self.tournament)
        for spec in new_role_specs(row["data"] for row in rows):
            if spec["name"].strip().lower() in builtin_names:
                raise ValidationError(
                    f"{spec['name']!r} is a built-in role here now: upload the file again"
                )
            role, created = Role.objects.get_or_create(
                tournament=self.tournament,
                league_id=spec["league_pk"],
                name=spec["name"],
                permission="",
                defaults={"sport": sports.get(spec["league_pk"], "")},
            )
            self.created_roles += created
            pks[spec_key(spec)] = role.pk
        return pks

    def role_token(self, spec) -> str:
        """A built-in role's key, or the custom role's pk as a string."""
        return spec["builtin"] or str(spec["pk"] or self.role_pks[spec_key(spec)])

    def fail(self, message):
        logger.warning(
            "volunteer_import_confirm_failed",
            extra={"tournament_id": self.tournament.pk, "actor_email": self.request.user.email},
        )
        messages.error(self.request, message)
        return redirect(self.url("tournament:people_import"))
