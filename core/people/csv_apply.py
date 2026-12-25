"""Writing a confirmed people import: the people, the custom roles the file names, and the roles
new people get."""

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError

from core.importing import ImportWriter, ParsedRow, Unconfirmed
from core.models import Person, Role
from core.people.csv_import import new_role_specs, spec_key
from core.people.default_roles import may_move_account
from core.people.role_tokens import assign_roles, grant_staff_defaults
from core.people.service import builtin_role_names
from core.roles import ROLES

#: The question behind the preview's staff box.
CONFIRM_STAFF = "Tick the box to confirm the staff roles, accounts and emails before importing."


class PersonWriter(ImportWriter):
    """``default_keys``: the tournament's default roles the host left ticked, given to every new
    person with an email on top of the file's roles (#413). ``granted`` lists
    ``(person, permission keys)`` for the role mails."""

    audit_kind = "volunteer_csv"
    model = Person
    noun = "volunteer"
    clash = "a duplicate email or another constraint collision"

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

    def __init__(self, request, tournament, default_keys=()):
        super().__init__(request, tournament)
        self.default_keys = default_keys
        self.granted: list[tuple[Person, list[str]]] = []
        self.created_roles = 0

    def label(self, row):
        return repr(f"{row.data['first_name']} {row.data['last_name']}".strip())

    def outcome(self, summary):
        # Counted here, not from the preview: a role the file invents may have been added
        # by hand between preview and confirm.
        roles = f", {self.created_roles} new role(s) created" if self.created_roles else ""
        return super().outcome(summary) + roles

    def apply(self, rows):
        users = get_user_model().objects
        accounts_before = users.count()
        self.role_pks = self.ensure_roles(rows)
        for self.row in rows:
            self.write_row(self.row)
        # Staff grants need the tick; a referee role (a label, not a key) does not. The preview
        # did not count one when a grant was revoked or an account removed since.
        grants = sum(key in ROLES for _, keys in self.granted for key in keys)
        if grants and not self.ticked("confirm_staff"):
            raise Unconfirmed(
                CONFIRM_STAFF,
                staff_grants=grants,
                new_accounts=users.count() - accounts_before,
                emails=grants,
            )

    def write_row(self, row: ParsedRow):
        data = row.data
        creating = row.action == "create"
        if creating:
            person = Person(tournament=self.tournament)
        else:
            person = Person.objects.select_for_update(no_key=True).get(
                pk=row.existing_pk, tournament=self.tournament
            )
            self.check_email_move(person, data["email"])
        for name in self.SCALAR_FIELDS:
            if creating or data[name] not in (None, ""):
                setattr(person, name, data[name])
        person.full_clean()
        person.save()
        if data["experience_pks"]:
            person.experience.set(data["experience_pks"])
        # Who actually works where is decided in the scoreboard, so a re-import of the
        # registration export never touches assignments a host already made.
        if not creating:
            return
        keys = []
        if data["assigned_role_specs"]:
            tokens = {self.role_token(spec) for spec in data["assigned_role_specs"]}
            keys += assign_roles(person, tokens, by=self.request.user)
        # Best effort: no email, or an account that cannot hold roles, just gets none.
        if person.email:
            keys += grant_staff_defaults(person, self.default_keys, by=self.request.user)
        if keys:
            self.granted.append((person, keys))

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
        for spec in new_role_specs(row.data for row in rows):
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
