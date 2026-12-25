"""Writing a confirmed team import: the teams of one league and their contacts."""

from core.importing import ImportWriter, ParsedRow
from core.models import League, Team
from core.teams.contacts import apply_decisions, contact_fields, legacy_contacts
from soccer.referees.affiliation_import import settled_conflicts


class TeamWriter(ImportWriter):
    audit_kind = "team_csv"
    model = Team
    noun = "team"
    clash = "a duplicate name or start number, or another constraint collision"

    def __init__(self, request, league):
        super().__init__(request, league.tournament)
        self.league = league

    def label(self, row):
        return f"team {row.data.get('name', '')!r}"

    def apply(self, rows):
        # Serialise concurrent confirms on the same league.
        League.objects.select_for_update().get(pk=self.league.pk)
        with settled_conflicts(self.tournament, confirmed=self.ticked("confirm_unassign")):
            self.free_start_numbers(rows)
            for self.row in rows:
                self.write_row(self.row)

    def free_start_numbers(self, rows):
        """Take their start number from the teams that get another one while a different row of
        the file wants theirs (two teams that swap): each number is unique in the league at
        every write, so the rows could not be saved one after the other."""
        wanted = {
            row.data["start_number"]: row.existing_pk
            for row in rows
            if row.data.get("start_number") is not None
        }
        moving = set(wanted.values()) - {None}
        for team in Team.objects.select_for_update().filter(
            league=self.league, pk__in=moving, start_number__in=wanted
        ):
            if wanted[team.start_number] != team.pk:
                team.start_number = None
                team.save(update_fields=["start_number"])

    def write_row(self, row: ParsedRow):
        data = dict(row.data)
        contacts = data.pop("contacts", None)
        if row.action == "create":
            team = Team(league=self.league, **data)
        else:
            team = Team.objects.select_for_update().get(pk=row.existing_pk, league=self.league)
            for name, value in data.items():
                if name == "members":
                    continue  # preserved historical text, not editable
                if value not in (None, ""):  # sparse update: blank cell = leave alone
                    setattr(team, name, value)
        team.full_clean()
        team.save()
        if contacts is None:
            # Addresses in the mentor and member columns are added; a contact edited in the
            # structured form keeps its details.
            contacts = legacy_contacts(
                data.get("mentor_email", ""), data.get("mentor_name", ""), data.get("members", "")
            )
            carried, keep = {}, set()
        else:
            contacts, carried, keep = self.settle_contacts(team, row, contacts)
            team.contacts.exclude(email__in=keep).delete()
        for contact in contacts:
            if contact["email"] not in keep:
                team.contacts.get_or_create(
                    email=contact["email"],
                    defaults=contact_fields(
                        contact, carried.get(contact["email"]), self.request.user
                    ),
                )

    def settle_contacts(self, team, row, contacts):
        """The file's contact list after the host's choice for every stored contact that would
        lose consent (``apply_decisions``). Blank messaging and consent cells keep what a
        contact already had (#384)."""
        stored = team.contacts.values(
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
        chosen = [
            self.request.POST.get(f"decision-{row.row_number}-{n}", "replace")
            for n in range(len(row.decisions))
        ]
        return apply_decisions(contacts, {c["email"]: c for c in stored}, row.decisions, chosen)
