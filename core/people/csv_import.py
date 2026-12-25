"""Pure (no writes, no request) parser for the volunteer-import CSV.

Names in the file are resolved to primary keys here, against catalogues loaded once
per import, so the confirm step only has to write rows.
"""

from __future__ import annotations

from typing import IO

from django.contrib.auth import get_user_model
from django.db.models.functions import Lower
from django_countries import Countries

from core.affiliation import clean_name, name_key
from core.csv_safe import csv_safe, csv_unsafe
from core.importing import (
    ParsedImport,
    ParsedRow,
    check_email,
    check_length,
    csv_text,
    flag_same,
    read_table,
    row_errors,
    summarize,
)
from core.models import Person
from core.people.models import REFEREE_WISH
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
_COUNTRY_CODES = frozenset(dict(Countries()))

LIST_SEPARATOR = ";"
# "Rescue · Maze Judge", "Rescue - Maze Judge" and "Rescue/Maze Judge" all address one
# role. The hyphen needs its spaces, so a bare role like "Set-up crew" stays whole.
_ROLE_QUALIFIERS = ("·", "/", " - ")

_AMBIGUOUS = object()


def _put(index: dict, key: str | tuple, value):
    """Second entry under one key makes it ambiguous, never a silent overwrite."""
    if isinstance(key, str):
        key = name_key(key)
    index[key] = _AMBIGUOUS if key in index else value


def _name_key(first: str, last: str) -> tuple[str, str]:
    """A tuple, so no character inside a name can shift where first ends and last begins."""
    return name_key(first), name_key(last)


def _split_role(entry: str) -> tuple[str, str]:
    """``Rescue · Maze Judge`` -> ``("Rescue", "Maze Judge")``; unqualified -> ``("", entry)``."""
    for qualifier in _ROLE_QUALIFIERS:
        if qualifier in entry:
            head, _, tail = entry.partition(qualifier)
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
        self.events: dict[str, object] = {}
        for event in tournament.volunteer_events.all():
            _put(self.events, f"{event.name} ({event.year})", event.pk)
            _put(self.events, event.name, event.pk)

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
            return LINKED_ELSEWHERE.format(email=email)
        if not is_active and any((pk, key) not in self.staff_grants for key in role_keys):
            return DEACTIVATED.format(email=email)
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
    for choice in choices:
        if wanted in (choice.value.lower(), choice.label.lower()):
            return choice.value
    errors[field_name] = f"Not one of {' / '.join(choices.values)}: {value!r}"
    return ""


def _split_list(value: str) -> list[str]:
    return [clean_name(part) for part in value.split(LIST_SEPARATOR) if part.strip()]


def _resolve_events(entries, events, errors) -> list[int]:
    """Event names to pks, preserving order; first failure wins the field's error slot."""
    pks: list[int] = []
    for entry in entries:
        found = events.get(name_key(entry))
        if found is None:
            errors.setdefault(
                "experience",
                f"Unknown past tournament: {entry!r}. Add it under Volunteers → Setup first.",
            )
        elif found is _AMBIGUOUS:
            errors.setdefault(
                "experience",
                f"Ambiguous past tournament: {entry!r} matches more than one entry; "
                "qualify it or rename one of them.",
            )
        elif found in pks:
            errors.setdefault("experience", f"Repeated past tournament: {entry!r}.")
        else:
            pks.append(found)
    return pks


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
        return f"Missing role name in {entry!r}."
    league_pk = None
    if league_name:
        league_pk = catalog.leagues.get(name_key(league_name))
        if league_pk is None:
            return (
                f"Unknown league {league_name!r} in {entry!r}. "
                "Add the league to the tournament first."
            )
        if league_pk is _AMBIGUOUS:
            return f"Ambiguous league {league_name!r} in {entry!r}."

    existing = catalog.roles.get(name_key(_role_key(league_name, role_name)))
    if existing is None and not league_name:
        labelled = catalog.role_labels.get(name_key(role_name))
        if labelled is _AMBIGUOUS:
            existing = _AMBIGUOUS
        elif labelled is not None:
            existing, league_pk, role_name = labelled
    if existing is _AMBIGUOUS:
        return (
            f"Ambiguous role: {entry!r} matches roles in more than one league; "
            "write it as 'League · Role'."
        )
    # Built-in roles exist in every tournament, so this is "League · Rescue judge":
    # creating that would be a custom role that looks the same and does nothing.
    if existing is None and role_name.lower() in catalog.builtin_names:
        builtin = catalog.builtin_keys.get(role_name.lower())
        name = catalog.role_names[builtin] if builtin else role_name
        return f"{name!r} is a built-in role: write it without a league."
    return {"pk": existing, "builtin": "", "league_pk": league_pk, "name": role_name}


def _parse_age(value: str, errors: dict) -> int | None:
    if not value:
        return None
    try:
        age = int(value)
    except ValueError:
        errors["age"] = f"Not a whole number: {value!r}"
        return None
    if not 10 <= age <= 120:
        errors["age"] = "Age must be between 10 and 120."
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
            errors.setdefault("assigned_roles", f"Repeated role: {entry!r}.")
        else:
            seen.add(spec_key(spec))
            specs.append(spec)
    return specs


def _parse_row(raw: dict, row_number: int, catalog: _Catalog) -> ParsedRow:
    errors = row_errors(raw)

    def cell(key: str) -> str:
        return csv_unsafe((raw.get(key) or "").strip())

    external_id = cell("id")
    check_length(external_id, "id", 64, errors)

    first_name, last_name = clean_name(cell("first_name")), clean_name(cell("last_name"))
    if not first_name:
        errors["first_name"] = "Required."
    if not last_name:
        errors["last_name"] = "Required."

    email = cell("email").lower()
    check_email(email, "email", errors)

    age = _parse_age(cell("age"), errors)

    country = cell("country").upper()
    if country and country not in _COUNTRY_CODES:
        errors["country"] = f"Not a valid ISO-2 country code: {cell('country')!r}"
        country = ""

    notes = cell("notes")
    check_length(notes, "notes", 1000, errors)
    preferences = cell("preferences")
    check_length(preferences, "preferences", 1000, errors)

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
        "experience_pks": _resolve_events(_split_list(cell("experience")), catalog.events, errors),
        "assigned_role_specs": _resolve_roles(_split_list(cell("assigned_roles")), catalog, errors),
    }

    row = ParsedRow(row_number, "create", data, errors=errors)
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
        problem = refused_message(catalog.role_names[key] for key in refused)
    elif not email:
        problem = "Staff roles are given to a sign-in account, which needs an email address."
    else:
        problem = catalog.staff_account_problem(email, staff_keys)
    if problem:
        row.refuse("assigned_roles", problem)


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
            row.refuse(
                "last_name",
                "Several volunteers already share this name; add an id or email to say which one.",
            )
            return
        row.existing_pk = found

    email_owner = catalog.by_email.get(data["email"]) if data["email"] else None
    if email_owner is not None and email_owner != row.existing_pk:
        row.refuse("email", "Another volunteer in this tournament already uses that email address.")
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


def parse_volunteers_csv(
    upload: IO[bytes], tournament, grantable=None, default_keys=()
) -> ParsedImport:
    """``grantable``: the staff role keys the importing user may grant (``None``: any);
    a row giving any other staff role is an error, as it would be on People.
    ``default_keys``: the tournament's default roles (#413), which every new volunteer with
    an email also gets on confirm, so the preview counts them as staff grants."""
    table = read_table(upload, COLUMN_ORDER)
    emails = {(raw.get("email") or "").strip().lower() for _, raw in table.rows} - {""}
    catalog = _Catalog(tournament, emails, grantable)
    rows = [_parse_row(raw, row_number, catalog) for row_number, raw in table.rows]
    flag_same(
        rows,
        _identity_keys,
        "first_name",
        lambda row, others: f"Same person as row(s) {others} in this file.",
    )
    summary = summarize(rows)
    summary["new_roles"] = len(new_role_specs(row.data for row in rows if row.action != "error"))
    summary.update(_staff_effects(rows, catalog, default_keys))
    return ParsedImport(rows=rows, summary=summary)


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


def new_role_specs(rows_data) -> list[dict]:
    """Distinct roles that rows' ``data`` mention but the tournament does not have yet."""
    seen: dict[tuple, dict] = {}
    for data in rows_data:
        for spec in data["assigned_role_specs"]:
            if spec["pk"] is None and not spec["builtin"]:
                seen.setdefault(spec_key(spec), spec)
    return list(seen.values())


def csv_template(tournament) -> str:
    """Header plus one example row, wired to this tournament's own leagues and events.

    Handed out as a download so a manual import starts from a file that already parses:
    cells whose vocabulary this tournament does not have yet are left empty rather than
    filled with a name the parser would reject.
    """
    league = tournament.leagues.order_by("order", "name").first()
    event = tournament.volunteer_events.first()
    example = {
        "id": "42",
        "first_name": "Ada",
        "last_name": "Lovelace",
        "email": "ada@example.org",
        "gender": "female",
        "age": "31",
        "country": "GB",
        "english_proficiency": "fluent",
        # Host-typed names: made spreadsheet-safe below like every non-literal cell.
        "experience": csv_safe(event) if event else "",
        "preferences": "Maze judge first, otherwise referee",
        "assigned_roles": csv_safe(f"{league.name} · Maze Judge")
        if league
        else "Registration Desk",
        "notes": "Available from Friday",
    }
    return csv_text(COLUMN_ORDER, [example], "\n")
