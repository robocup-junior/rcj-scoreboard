"""The people CSV import. Organizers only."""

from django.contrib.auth import get_user_model
from django.utils.functional import cached_property

from core.forms.csv_import import CsvUploadForm
from core.importing import MAX_ROWS, Unconfirmed, changed_cells, describe_overwrites
from core.people.csv_apply import CONFIRM_STAFF, PersonWriter
from core.people.csv_import import COLUMN_ORDER, csv_template, parse_volunteers_csv
from core.people.default_roles import default_keys_given_by
from core.people.role_tokens import role_names
from core.people.service import grantable_keys
from core.views.people import _notify, _PeopleManagerMixin
from core.web.csv_import import (
    ImportConfirmView,
    ImportSource,
    ImportTemplateView,
    ImportUploadView,
)

_LABELS = {
    "external_id": "ID",
    "first_name": "first name",
    "last_name": "last name",
    "email": "email",
    "gender": "gender",
    "age": "age",
    "country": "country",
    "english_proficiency": "English",
    "notes": "notes",
    "preferences": "preferences",
}


class _PeopleImport(_PeopleManagerMixin, ImportSource):
    area = "people"
    list_route = "tournament:people"
    template_type = "text/csv"

    @cached_property
    def default_keys(self) -> list[str]:
        """The default roles this host gives, without those they unticked in the preview."""
        keys = default_keys_given_by(self.tournament, self.request.user)
        if self.request.POST.get("default_roles_shown"):
            kept = self.request.POST.getlist("default_roles")
            keys = [key for key in keys if key in kept]
        return keys

    def template_file(self):
        return "volunteers-template.csv", csv_template(self.tournament)

    def parse(self, upload):
        return parse_volunteers_csv(
            upload,
            self.tournament,
            grantable=grantable_keys(self.request.user, self.tournament),
            default_keys=self.default_keys,
        )

    def preview(self, parsed):
        labels = role_names(self.tournament)
        replaces = describe_overwrites(
            parsed.rows, self.tournament.people, "volunteer", self.describe
        )
        by = "the values from your file; blank cells and assigned roles are left as they are"
        if created := parsed.summary["create"]:
            by += f"; {created} new volunteer{'s' if created != 1 else ''} added"
        return {
            "replace_confirm": {"replaces": replaces, "by": by},
            "default_roles": [{"key": key, "label": labels[key]} for key in self.default_keys],
            "people": [] if parsed.summary["error"] else self.people_who_get_roles(parsed.rows),
        }

    @staticmethod
    def describe(row, person):
        changes = changed_cells(person, row.data, _LABELS)
        if events := row.data.get("experience_pks"):
            changes.append(f"past tournaments replaced by the {len(events)} in the file")
        return person.full_name, "; ".join(changes) or "no change"

    def people_who_get_roles(self, rows) -> list[dict]:
        """New volunteers with an email who get a login account and a roles email on Confirm.

        That is every new volunteer with an email when the tournament has default roles, and
        otherwise the ones whose row names a staff role. Updated volunteers get neither.
        """
        wanted = [
            row.data
            for row in rows
            if row.action == "create"
            and row.data["email"]
            and (
                self.default_keys
                or any(spec["builtin"] for spec in row.data["assigned_role_specs"])
            )
        ]
        known = {
            email.lower()
            for email in get_user_model()
            .objects.filter(email__in={data["email"] for data in wanted})
            .values_list("email", flat=True)
        }
        return [
            {
                "name": f"{data['first_name']} {data['last_name']}".strip(),
                "email": data["email"],
                "has_account": data["email"] in known,
            }
            for data in wanted
        ]

    def check_ticks(self, stash):
        if stash["summary"]["staff_grants"] and self.request.POST.get("confirm_staff") != "on":
            raise Unconfirmed(CONFIRM_STAFF)

    def writer(self, stash):
        return PersonWriter(self.request, self.tournament, self.default_keys)

    def committed(self, writer):
        _notify(writer.granted)


class PeopleImportTemplateView(_PeopleImport, ImportTemplateView):
    pass


class PeopleImportUploadView(_PeopleImport, ImportUploadView):
    form_class = CsvUploadForm

    def get_form_title(self):
        return "Import people"

    def get_context_data(self, **kwargs):
        return super().get_context_data(
            csv_header=",".join(COLUMN_ORDER), max_rows=MAX_ROWS, **kwargs
        )


class PeopleImportConfirmView(_PeopleImport, ImportConfirmView):
    def stale(self, stash):
        """Shows the newest preview right away, without the older page's role ticks."""
        return self.ask(
            stash,
            "This preview is out of date because a newer file was uploaded. Check the latest "
            "preview below and confirm that one.",
            default_roles_shown=False,
        )

    def ask(self, stash, question, *, default_roles_shown=True):
        """The default roles as the host ticked them go along as hidden inputs."""
        return super().ask(
            stash,
            question,
            status=400,
            default_roles=[],
            people=[],
            default_roles_shown=default_roles_shown,
            selected_default_roles=self.default_keys,
        )
