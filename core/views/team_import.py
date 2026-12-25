"""The team CSV import of a league. Needs ``league.configure``."""

from django.views.generic import TemplateView

from core.forms.csv_import import CsvUploadForm
from core.importing import changed_cells, describe_overwrites
from core.mixins import CapabilityRequiredMixin, LeagueScopedMixin
from core.roles import Cap
from core.teams.contacts import decision_labels, import_decisions
from core.teams.csv_apply import TeamWriter
from core.teams.csv_import import example_csv, minimal_csv, parse_teams_csv
from core.web.csv_import import (
    ImportConfirmView,
    ImportSource,
    ImportTemplateView,
    ImportUploadView,
)
from soccer.referees.affiliation_import import new_conflicts
from soccer.referees.conflict_alerts import notify_new_conflicts

_LABELS = {
    "start_number": "start number",
    "seed": "seed",
    "organizations": "school",
    "regions": "region",
    "mentor_name": "mentor name",
    "mentor_email": "mentor email",
}


class _TeamImport(CapabilityRequiredMixin, LeagueScopedMixin, ImportSource):
    required_caps = Cap.LEAGUE_CONFIGURE
    area = "team"
    list_route = "tournament:team_list"

    @property
    def owner(self):
        return self.league

    def template_file(self):
        # The BOM makes Excel read the file as UTF-8; the parser strips it again.
        return f"teams-{self.league.abbrev}-example.csv", "\ufeff" + example_csv()

    def parse(self, upload):
        return parse_teams_csv(upload, self.league)

    def preview(self, parsed):
        teams = self.league.teams.prefetch_related("contacts")
        replaces = describe_overwrites(parsed.rows, teams, "team", self.describe)
        created = parsed.summary["create"]
        return {
            "consent_losses": sum(len(row.decisions) for row in parsed.rows),
            # The decision pick lists sit in the table, outside the confirm form.
            "confirm_form_attrs": {"form": "import-confirm-form"},
            "affiliation_conflicts": []
            if parsed.summary["error"]
            else new_conflicts(parsed.rows, self.league.teams),
            "replace_confirm": {
                "replaces": replaces,
                "by": f"the values from your file, plus {created} new "
                f"team{'s' if created != 1 else ''} added"
                if created
                else "the values from your file; blank cells leave the current value alone",
            },
        }

    @staticmethod
    def describe(row, team):
        """What the row changes on ``team``; a stored contact that would lose its consent gets a
        decision on the row."""
        changes = changed_cells(team, row.data, _LABELS)
        contacts = row.data.get("contacts")
        if contacts is not None:
            stored = [
                {"email": c.email, "name": c.name, "consent_at": c.consent_at}
                for c in team.contacts.all()
            ]
            changes.append(f"contacts: {len(stored)} replaced by {len(contacts)}")
            row.decisions = import_decisions(stored, contacts)
            for decision in row.decisions:
                decision["options"] = [
                    {"value": choice, "label": label}
                    for choice, label in decision_labels(decision).items()
                ]
        return team.name, "; ".join(changes) or "nothing changes"

    def writer(self, stash):
        return TeamWriter(self.request, self.league)

    def committed(self, writer):
        # New affiliations can leave confirmed-away conflicts standing: tell the committee.
        notify_new_conflicts(self.tournament)


class TeamImportTemplateView(_TeamImport, ImportTemplateView):
    pass


class TeamImportExampleView(CapabilityRequiredMixin, LeagueScopedMixin, TemplateView):
    """The example file as text on a page, with a copy button, for hosts who cannot or would
    rather not download it (the setup wizard's Teams step links here)."""

    required_caps = Cap.LEAGUE_CONFIGURE
    template_name = "team/import_example.html"

    def get_context_data(self, **kwargs):
        return super().get_context_data(
            example_csv=minimal_csv(), full_example_csv=example_csv("\n"), **kwargs
        )


class TeamImportUploadView(_TeamImport, ImportUploadView):
    form_class = CsvUploadForm

    def get_form_title(self):
        return f"Import teams — {self.league.name}"


class TeamImportConfirmView(_TeamImport, ImportConfirmView):
    pass
