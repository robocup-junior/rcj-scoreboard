"""Pure (no writes, no request) parser for the volunteer-import CSV.

Names in the file are resolved to primary keys here, against catalogues loaded once
per import, so the confirm step only has to write rows.
"""

from __future__ import annotations

import csv
import io
import re
from typing import IO

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db.models.functions import Lower
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import override

from core.csv_io import (
    COUNTRY_CODES as _COUNTRY_CODES,
)
from core.csv_io import (
    EXTRA_CELLS_KEY as _EXTRA_CELLS_KEY,
)
from core.csv_io import (
    ParsedImport,
    ParsedRow,
    read_csv,
    summarize,
)
from core.csv_io import (
    check_length as _check_length,
)
from core.csv_io import (
    email_validator as _email_validator,
)
from core.csv_safe import csv_safe, csv_unsafe
from core.models import PastTournament, Person
from core.people.models import REFEREE_WISH
from core.people.names import shown_role_name
from core.people.past_tournaments import (
    FIRST_YEAR,
    NAME_LENGTH,
    PastRole,
    newest_first,
    same_key,
)
from core.people.role_tokens import DEACTIVATED, role_names
from core.people.service import (
    BUILTIN_BY_LABEL,
    LINKED_ELSEWHERE,
    builtin_role_names,
    held_permissions,
    refused_message,
)

# Documented order for the header row shown on the upload page.
COLUMN_ORDER = (
    "id",
    "first_name",
    "last_name",
    "email",
    "gender",
    "age",
    "country",
    "english_proficiency",
    "experience",
    "preferences",
    "assigned_roles",
    "notes",
)
EXPECTED_COLUMNS = frozenset(COLUMN_ORDER)
CSV_TEMPLATE_HEADER = ",".join(COLUMN_ORDER)

LIST_SEPARATOR = ";"
# "Rescue · Maze Judge", "Rescue - Maze Judge" and "Rescue/Maze Judge" all address one
# role. The hyphen needs its spaces, so a bare role like "Set-up crew" stays whole.
_ROLE_QUALIFIERS = ("·", "/", " - ")

_AMBIGUOUS = object()


def _put(index: dict, key: str | tuple, value):
    """Second entry under one key makes it ambiguous, never a silent overwrite."""
    if isinstance(key, str):
        key = key.strip().lower()
    index[key] = _AMBIGUOUS if key in index else value


def _name_key(first: str, last: str) -> tuple[str, str]:
    """A tuple, so no character inside a name can shift where first ends and last begins."""
    return first.strip().lower(), last.strip().lower()


def _split_role(entry: str) -> tuple[str, str]:
    """``Rescue · Maze Judge`` -> ``("Rescue", "Maze Judge")``; unqualified -> ``("", entry)``."""
    for qualifier in _ROLE_QUALIFIERS:
        if qualifier in entry:
            head, _sign, tail = entry.partition(qualifier)
            return head.strip(), tail.strip()
    return "", entry.strip()


def _role_key(league: str, name: str) -> str:
    """One lookup key whichever qualifier spelling the file used."""
    return f"{league} - {name}" if league else name


class _Catalog:
    """Every name a row may reference, loaded once instead of per row."""

    def __init__(self, tournament, emails=(), grantable=None):
        # Staff role keys the importing user may grant; None: no limit (parser tests).
        self.grantable = grantable
        # What each built-in role is called here (organizers may rename them), for the refusals,
        # and every name it goes by (code label, sport label, stored name) for the lookup.
        self.role_names = role_names(tournament)
        self.builtin_keys = {
            **{name: preset.key for name, preset in BUILTIN_BY_LABEL.items()},
            **{name.lower(): key for key, name in self.role_names.items()},
        }
        # Every name a custom role may not take (the referee role's too), for the refusals.
        self.builtin_names = builtin_role_names(tournament)
        self.past_tournaments: dict[str, object] = {}
        for past in PastTournament.objects.all():
            _put(self.past_tournaments, f"{past.name} ({past.year})", (past.name, past.year))
            _put(self.past_tournaments, past.name, (past.name, past.year))

        # Leagues are the tournament's own competition leagues, addressable by either
        # their name or their abbrev; they are configuration, so an import never
        # creates them.
        self.leagues: dict[str, object] = {}
        league_tokens: dict[int, tuple[str, str]] = {}
        for league in tournament.leagues.all():
            league_tokens[league.pk] = (league.name, league.abbrev)
            _put(self.leagues, league.name, league.pk)
            _put(self.leagues, league.abbrev, league.pk)

        self.roles: dict[str, object] = {}
        # Display labels ("RMZ Judge"), consulted only when no role has that bare name,
        # so an exact general-role name always wins. Values: (pk, league pk, name).
        self.role_labels: dict[str, object] = {}
        for role in tournament.roles.filter(permission=""):
            for token in league_tokens.get(role.league_id, ()):
                _put(self.roles, _role_key(token, role.name), role.pk)
            if role.league_id is not None:
                abbrev = league_tokens[role.league_id][1]
                _put(
                    self.role_labels, f"{abbrev} {role.name}", (role.pk, role.league_id, role.name)
                )
            _put(self.roles, role.name, role.pk)
            if role.is_referee:
                # Files written before the role was named like the other Soccer roles say
                # "Referee" (what a referee wish is called).
                _put(self.roles, REFEREE_WISH, role.pk)

        self.by_external_id: dict[str, int] = {}
        self.by_email: dict[str, int] = {}
        self.by_name: dict[tuple[str, str], object] = {}
        for pk, first, last, email, external_id in tournament.people.values_list(
            "pk", "first_name", "last_name", "email", "external_id"
        ):
            if external_id:
                self.by_external_id[external_id.strip().lower()] = pk
            if email:
                self.by_email[email.strip().lower()] = pk
            _put(self.by_name, _name_key(first, last), pk)

        # Login accounts a new staff-role row would be linked to, as ``link_account`` finds them.
        self.accounts: dict[str, tuple[int, bool]] = {}
        if emails:
            users = get_user_model().objects.annotate(email_lower=Lower("email"))
            for pk, email, is_active in (
                users.filter(email_lower__in=emails)
                .order_by("pk")
                .values_list("pk", "email_lower", "is_active")
            ):
                self.accounts.setdefault(email, (pk, is_active))
        self.linked_users = set(
            tournament.people.exclude(user=None).values_list("user_id", flat=True)
        )
        self.staff_grants = set(
            held_permissions(person__tournament=tournament, person__user__isnull=False).values_list(
                "person__user_id", "role__permission"
            )
        )

    def staff_account_problem(self, email: str, role_keys) -> str:
        """Why ``core.people.role_tokens.assign_roles`` would refuse this new volunteer, or ``""``."""
        account = self.accounts.get(email)
        if account is None:
            return ""
        pk, is_active = account
        if pk in self.linked_users:
            return LINKED_ELSEWHERE % {"email": email}
        if not is_active and any((pk, key) not in self.staff_grants for key in role_keys):
            return DEACTIVATED % {"email": email}
        return ""

    def new_grants(self, email: str, role_keys) -> list[str]:
        """The staff roles a new volunteer row would actually add (each one is mailed)."""
        account = self.accounts.get(email)
        if account is None:
            return list(role_keys)
        return [key for key in role_keys if (account[0], key) not in self.staff_grants]


def _match_choice(value: str, choices, field_name: str, errors: dict) -> str:
    if not value:
        return ""
    wanted = value.lower()
    with override("en"):  # a file reads the same whoever uploads it
        for choice in choices:
            if wanted in (choice.value.lower(), str(choice.label).lower()):
                return choice.value
    errors[field_name] = _("Not one of %(choices)s: %(value)s") % {
        "choices": " / ".join(choices.values),
        "value": repr(value),
    }
    return ""


def _split_list(value: str) -> list[str]:
    return [part.strip() for part in value.split(LIST_SEPARATOR) if part.strip()]


_NAME_WITH_YEAR = re.compile(r"(?P<name>.+?)\s*\((?P<year>\d{4})\)")
_YEAR = re.compile(r"(?<!\d)(?:19|20)\d{2}(?!\d)")


def _past_tournament(entry: str) -> tuple[str, int] | None:
    """Name and year of a tournament that is not on the site's list; None without a year."""
    if match := _NAME_WITH_YEAR.fullmatch(entry):
        name, year = match["name"], int(match["year"])
    elif match := _YEAR.search(entry):
        name, year = entry, int(match[0])
    else:
        return None
    if len(name) > NAME_LENGTH or not FIRST_YEAR <= year <= timezone.localdate().year:
        return None
    return name, year


def _resolve_past_tournaments(entries, known, errors) -> list[dict]:
    """The tournaments a volunteer helped at, as entries of ``Person.past_tournaments``. One that
    is not on the site's list is kept under its own name; first failure wins the error slot."""
    found: dict[tuple[int, str], tuple[str, int]] = {}
    for entry in entries:
        past = known.get(entry.lower()) or _past_tournament(entry)
        if past is None:
            errors.setdefault(
                "experience",
                _(
                    "Past tournament without a year: %(entry)s. Write it as Name (Year), with a "
                    "year from %(first)s to %(last)s."
                )
                % {
                    "entry": repr(entry),
                    "first": FIRST_YEAR,
                    "last": timezone.localdate().year,
                },
            )
        elif past is _AMBIGUOUS:
            errors.setdefault(
                "experience",
                _("Ambiguous past tournament: %(entry)s matches more than one entry; add the year.")
                % {"entry": repr(entry)},
            )
        elif same_key(*past) in found:
            errors.setdefault(
                "experience", _("Repeated past tournament: %(entry)s.") % {"entry": repr(entry)}
            )
        else:
            found[same_key(*past)] = past
    return newest_first(
        {"name": name, "year": year, "role": PastRole.VOLUNTEER.value}
        for name, year in found.values()
    )


def spec_key(spec: dict) -> tuple:
    """What makes two role specs the same role: its league and name."""
    return spec["league_pk"], spec["name"].lower()


def _resolve_role(entry: str, catalog: _Catalog) -> dict | str:
    """The role spec for one list entry, or the reason it cannot be used.

    Roles a file may invent: an unknown name becomes a spec (``pk`` None) the confirm step
    creates. Leagues are not invented — they are tournament configuration — so an unknown
    league qualifier is still a row error.
    """
    # The app's own roles: unqualified names only (in code or as renamed here), resolved to
    # their built-in token.
    key = catalog.builtin_keys.get(entry.strip().lower())
    if key is not None:
        return {"pk": None, "builtin": key, "league_pk": None, "name": catalog.role_names[key]}
    league_name, role_name = _split_role(entry)
    if not role_name:
        return _("Missing role name in %(entry)s.") % {"entry": repr(entry)}
    league_pk = None
    if league_name:
        league_pk = catalog.leagues.get(league_name.lower())
        if league_pk is None:
            return _(
                "Unknown league %(league)s in %(entry)s. Add the league to the tournament first."
            ) % {"league": repr(league_name), "entry": repr(entry)}
        if league_pk is _AMBIGUOUS:
            return _("Ambiguous league %(league)s in %(entry)s.") % {
                "league": repr(league_name),
                "entry": repr(entry),
            }

    existing = catalog.roles.get(_role_key(league_name, role_name).lower())
    if existing is None and not league_name:
        labelled = catalog.role_labels.get(role_name.lower())
        if labelled is _AMBIGUOUS:
            existing = _AMBIGUOUS
        elif labelled is not None:
            existing, league_pk, role_name = labelled
    if existing is _AMBIGUOUS:
        return _(
            "Ambiguous role: %(entry)s matches roles in more than one league; write it as "
            "'League · Role'."
        ) % {"entry": repr(entry)}
    # Built-in roles exist in every tournament, so this is "League · Rescue judge":
    # creating that would be a custom role that looks the same and does nothing.
    if existing is None and role_name.lower() in catalog.builtin_names:
        builtin = catalog.builtin_keys.get(role_name.lower())
        name = catalog.role_names[builtin] if builtin else role_name
        return _("%(role)s is a built-in role: write it without a league.") % {"role": repr(name)}
    return {"pk": existing, "builtin": "", "league_pk": league_pk, "name": role_name}


def _parse_age(value: str, errors: dict) -> int | None:
    if not value:
        return None
    try:
        age = int(value)
    except ValueError:
        errors["age"] = _("Not a whole number: %(value)s") % {"value": repr(value)}
        return None
    if not 10 <= age <= 120:
        errors["age"] = _("Age must be between 10 and 120.")
        return None
    return age


def _resolve_roles(entries, catalog, errors) -> list[dict]:
    specs: list[dict] = []
    seen: set[tuple] = set()
    for entry in entries:
        spec = _resolve_role(entry, catalog)
        if isinstance(spec, str):
            errors.setdefault("assigned_roles", spec)
        elif spec_key(spec) in seen:
            errors.setdefault(
                "assigned_roles", _("Repeated role: %(entry)s.") % {"entry": repr(entry)}
            )
        else:
            seen.add(spec_key(spec))
            specs.append(spec)
    return specs


def _parse_row(raw: dict, row_number: int, catalog: _Catalog) -> ParsedRow:
    errors: dict[str, str] = {}

    def cell(key: str) -> str:
        return csv_unsafe((raw.get(key) or "").strip())

    if any((extra or "").strip() for extra in raw.get(_EXTRA_CELLS_KEY) or []):
        errors["__all__"] = _("Row has extra cells beyond the header columns.")

    external_id = cell("id")
    _check_length(external_id, "id", 64, errors)

    first_name, last_name = cell("first_name"), cell("last_name")
    if not first_name:
        errors["first_name"] = _("Required.")
    if not last_name:
        errors["last_name"] = _("Required.")

    email = cell("email").lower()
    if email:
        try:
            _email_validator(email)
        except ValidationError:
            errors["email"] = _("Not a valid email: %(value)s") % {"value": repr(email)}

    age = _parse_age(cell("age"), errors)

    country = cell("country").upper()
    if country and country not in _COUNTRY_CODES:
        errors["country"] = _("Not a valid ISO-2 country code: %(value)s") % {
            "value": repr(cell("country"))
        }
        country = ""

    notes = cell("notes")
    _check_length(notes, "notes", 1000, errors)
    preferences = cell("preferences")
    _check_length(preferences, "preferences", 1000, errors)

    data = {
        "external_id": external_id,
        "first_name": first_name,
        "last_name": last_name,
        "email": email,
        "gender": _match_choice(cell("gender"), Person.Gender, "gender", errors),
        "age": age,
        "country": country,
        "english_proficiency": _match_choice(
            cell("english_proficiency"), Person.English, "english_proficiency", errors
        ),
        "notes": notes,
        "preferences": preferences,
        "past_tournaments": _resolve_past_tournaments(
            _split_list(cell("experience")), catalog.past_tournaments, errors
        ),
        "assigned_role_specs": _resolve_roles(_split_list(cell("assigned_roles")), catalog, errors),
    }

    row = ParsedRow(
        row_number=row_number,
        action="error" if errors else "create",
        data=data,
        errors=errors,
    )
    _classify(row, catalog)
    _check_staff_account(row, catalog)
    return row


def _check_staff_account(row: ParsedRow, catalog: _Catalog) -> None:
    """A new volunteer's staff roles need a login account they can actually be given."""
    # Only new volunteers get assignments from a file (see the confirm view).
    staff_keys = [spec["builtin"] for spec in row.data["assigned_role_specs"] if spec["builtin"]]
    if row.action != "create" or not staff_keys:
        return
    email = row.data["email"]
    refused = set(staff_keys) - catalog.grantable if catalog.grantable is not None else set()
    if refused:
        problem = refused_message(shown_role_name(catalog.role_names[key]) for key in refused)
    elif not email:
        problem = _("Staff roles are given to a sign-in account, which needs an email address.")
    else:
        problem = catalog.staff_account_problem(email, staff_keys)
    if problem:
        row.action = "error"
        row.errors["assigned_roles"] = problem


def _classify(row: ParsedRow, catalog: _Catalog) -> None:
    """The file's own id wins, then the email, then a unique first/last name pair.

    Matching on the id is what makes a corrected export a re-import instead of a
    second copy of everybody. An unknown id is a new person, even if the email is
    known — which then clashes, and is reported here rather than at confirm.
    """
    data = row.data
    if data["external_id"]:
        row.existing_pk = catalog.by_external_id.get(data["external_id"].lower())
    elif data["email"]:
        row.existing_pk = catalog.by_email.get(data["email"])
    elif data["first_name"] and data["last_name"]:
        found = catalog.by_name.get(_name_key(data["first_name"], data["last_name"]))
        if found is _AMBIGUOUS:
            row.action = "error"
            row.errors.setdefault(
                "last_name",
                _(
                    "Several volunteers already share this name; add an id or email to say which "
                    "one."
                ),
            )
            return
        row.existing_pk = found

    email_owner = catalog.by_email.get(data["email"]) if data["email"] else None
    if email_owner is not None and email_owner != row.existing_pk:
        row.action = "error"
        row.errors.setdefault(
            "email", _("Another volunteer in this tournament already uses that email address.")
        )
    if row.existing_pk is not None and row.action == "create":
        row.action = "update"


def _identity_keys(row: ParsedRow) -> list[tuple]:
    """Everything that makes two rows the same volunteer: a shared key is a collision.

    The name only counts for a row with neither id nor email, as in ``_classify``.
    """
    data = row.data
    keys: list[tuple] = []
    if row.existing_pk is not None:
        keys.append(("pk", row.existing_pk))
    if data["external_id"]:
        keys.append(("id", data["external_id"].lower()))
    if data["email"]:
        keys.append(("email", data["email"]))
    if not data["external_id"] and not data["email"]:
        keys.append(("name", _name_key(data["first_name"], data["last_name"])))
    return keys


def _flag_file_duplicates(rows: list[ParsedRow]) -> None:
    """Two rows for one person would silently overwrite each other on confirm.

    Rows are linked through any shared identity (existing volunteer, id, email), so a
    row with an id and a row with only that person's email land in one group.
    """
    candidates = [row for row in rows if row.action != "error"]
    parent = list(range(len(candidates)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    first_with: dict[tuple, int] = {}
    for index, row in enumerate(candidates):
        for key in _identity_keys(row):
            owner = first_with.setdefault(key, index)
            parent[find(index)] = find(owner)

    groups: dict[int, list[ParsedRow]] = {}
    for index, row in enumerate(candidates):
        groups.setdefault(find(index), []).append(row)
    for dup_rows in groups.values():
        if len(dup_rows) < 2:
            continue
        for row in dup_rows:
            others = ", ".join(str(r.row_number) for r in dup_rows if r is not row)
            row.action = "error"
            row.errors["first_name"] = _("Same person as row(s) %(rows)s in this file.") % {
                "rows": others
            }


def parse_volunteers_csv(
    file_like: IO[bytes], tournament, grantable=None, default_keys=()
) -> ParsedImport:
    """``grantable``: the staff role keys the importing user may grant (``None``: any);
    a row giving any other staff role is an error, as it would be on People.
    ``default_keys``: the tournament's default roles (#413), which every new volunteer with
    an email also gets on confirm, so the preview counts them as staff grants."""
    data_rows = read_csv(file_like, EXPECTED_COLUMNS)
    if isinstance(data_rows, ParsedImport):
        return data_rows

    emails = {(raw.get("email") or "").strip().lower() for raw in data_rows} - {""}
    catalog = _Catalog(tournament, emails, grantable)
    rows = [_parse_row(raw, idx, catalog) for idx, raw in enumerate(data_rows, start=2)]
    _flag_file_duplicates(rows)
    summary = summarize(rows)
    summary["new_roles"] = len(new_role_specs(row.data for row in rows if row.action != "error"))
    summary.update(_staff_effects(rows, catalog, default_keys))
    return ParsedImport(rows=rows, file_errors=[], summary=summary)


def _staff_effects(rows, catalog, default_keys=()) -> dict:
    """What confirming would do beyond the volunteer rows: staff roles granted, login
    accounts created, and the role notification mails sent (one per granted role)."""
    grants = 0
    new_accounts = set()
    for row in rows:
        if row.action != "create":
            continue
        keys = [spec["builtin"] for spec in row.data["assigned_role_specs"] if spec["builtin"]]
        if row.data["email"]:
            keys += [key for key in default_keys if key not in keys]
        if not keys:
            continue
        grants += len(catalog.new_grants(row.data["email"], keys))
        if row.data["email"] not in catalog.accounts:
            new_accounts.add(row.data["email"])
    return {"staff_grants": grants, "new_accounts": len(new_accounts), "emails": grants}


def needs_staff_confirmation(summary: dict) -> bool:
    """Whether confirming grants staff roles, creates accounts or sends mail."""
    return bool(summary.get("staff_grants") or summary.get("new_accounts") or summary.get("emails"))


def new_role_specs(rows_data) -> list[dict]:
    """Distinct roles that rows' ``data`` mention but the tournament does not have yet."""
    seen: dict[tuple, dict] = {}
    for data in rows_data:
        for spec in data["assigned_role_specs"]:
            if spec["pk"] is None and not spec["builtin"]:
                seen.setdefault(spec_key(spec), spec)
    return list(seen.values())


def csv_template(tournament) -> str:
    """Header plus one example row, wired to this tournament's own leagues.

    Handed out as a download so a manual import starts from a file that already parses:
    cells whose vocabulary this tournament does not have yet are left empty rather than
    filled with a name the parser would reject.
    """
    league = tournament.leagues.order_by("order", "name").first()
    past = PastTournament.objects.first()
    example = {
        "id": "42",
        "first_name": "Ada",  # not translated
        "last_name": "Lovelace",  # not translated
        "email": "ada@example.org",
        "gender": "female",
        "age": "31",
        "country": "GB",
        "english_proficiency": "fluent",
        # Host-typed names: made spreadsheet-safe below like every non-literal cell.
        "experience": csv_safe(past) if past else "",
        "preferences": "Maze judge first, otherwise referee",  # not translated
        "assigned_roles": csv_safe(f"{league.name} · Maze Judge")  # not translated
        if league
        else "Registration Desk",  # not translated
        "notes": "Available from Friday",  # not translated
    }
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(COLUMN_ORDER)
    writer.writerow([example[column] for column in COLUMN_ORDER])
    return buffer.getvalue()
