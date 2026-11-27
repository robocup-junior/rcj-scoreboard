"""Pure (no writes, no request) parser for the bulk team-import CSV."""

from __future__ import annotations

import csv
import io
from collections import Counter
from dataclasses import dataclass, field
from typing import IO

from django.core.exceptions import ValidationError
from django.core.validators import EmailValidator
from django_countries import Countries

from core.affiliation import (
    parse_regions,
    split_organizations,
    validate_organizations,
    validate_regions,
)
from core.models import League
from core.regions import region_for_country
from core.teams import contact_kinds
from core.teams.contacts import MAX_CONTACTS, clean_contact, parse_contact_lines

CONTACT_COLUMNS = (
    "contact_kind",
    "contact_name",
    "contact_email",
    "contact_discord",
    "contact_phone",
    "contact_consent",
    "contact_keep",
)
AFFILIATION_COLUMNS = ("organizations", "regions")
# Header order of the example file. Only the contact and affiliation columns are optional.
COLUMNS = (
    "name",
    "seed",
    "start_number",
    "mentor_name",
    "mentor_email",
    "members",
    *AFFILIATION_COLUMNS,
    *CONTACT_COLUMNS,
)
# A team file needs only a name column; every other column is optional.
EXPECTED_COLUMNS = frozenset({"name"})
# Header spellings older files or other tools use, read as the current column.
HEADER_ALIASES = {
    "region": "regions",
    "organization": "organizations",
    "team": "name",
    "team_name": "name",
}
# Older files may put all of a team's contacts in one quoted ``contacts`` cell instead, and
# many still have a ``country`` column: it is read as a region (Q-COUNTRY), never stored.
_ALLOWED_COLUMNS = frozenset(COLUMNS) | {"contacts", "country"}

# Lines of the file, so a team with several contact lines counts once per line.
MAX_ROWS = 2000

# ``csv.DictReader`` restkey: cells beyond the header width land here.
_EXTRA_CELLS_KEY = "__extra__"

_email_validator = EmailValidator()

_COUNTRY_CODES: frozenset[str] = frozenset(dict(Countries()))  # volunteers still have a country


@dataclass
class ParsedRow:
    """``row_number`` counts the header as row 1; ``action`` is create / update / error,
    or ``contact`` for a line that adds a contact to the team row above it."""

    row_number: int
    action: str
    data: dict
    existing_pk: int | None = None
    errors: dict[str, str] = field(default_factory=dict)
    # Update rows only: human-readable "before → after" per changed field.
    diff: dict[str, str] = field(default_factory=dict)
    # Worth a look but no reason to block the import, keyed like ``errors``.
    warnings: dict[str, str] = field(default_factory=dict)
    # Contacts read from this line, for the preview; ``data["contacts"]`` holds the team's.
    contacts: list[dict] = field(default_factory=list)
    # Update rows with a contact list: stored contacts that would lose consent, each with the
    # host's options (see ``core.teams.contacts.import_decisions``).
    decisions: list[dict] = field(default_factory=list)


@dataclass
class ParsedImport:
    """``file_errors`` are whole-file problems; when present ``rows`` is empty."""

    rows: list[ParsedRow]
    file_errors: list[str]
    summary: dict
    # Referee import: the columns the file has, so absent ones can be left unchanged.
    columns: frozenset[str] = frozenset()
    # Whole-file notes that block nothing, e.g. a column that is read but no longer used.
    file_warnings: list[str] = field(default_factory=list)


def _file_error(*messages: str) -> ParsedImport:
    return ParsedImport(
        rows=[], file_errors=list(messages), summary={"create": 0, "update": 0, "error": 0}
    )


NUL_ERROR = "File contains NUL bytes. Save it as UTF-8 text (CSV UTF-8 in Excel) and re-upload."
JSON_NUL_ERROR = (
    "A value in the file contains a NUL character (\\u0000). Remove it and upload the file again."
)


def decode_upload(file_like: IO[bytes], *, nul_error: str = NUL_ERROR) -> str | ParsedImport:
    """The upload as text, or the ``ParsedImport`` holding why it cannot be read.

    NUL is refused for the whole file: no cell needs it, and PostgreSQL rejects it in
    text, so a row carrying one would fail at confirm instead of in the preview.
    """
    try:
        # utf-8-sig strips the BOM Excel puts in front of the first header.
        text = file_like.read().decode("utf-8-sig")
    except UnicodeDecodeError:
        return _file_error("File is not valid UTF-8.")
    if "\x00" in text:
        return _file_error(nul_error)
    return text


def contains_nul(value) -> bool:
    """Whether any string in a decoded JSON value (keys included) holds a NUL."""
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            if "\x00" in item:
                return True
        elif isinstance(item, list):
            stack.extend(item)
        elif isinstance(item, dict):
            stack.extend(item)
            stack.extend(item.values())
    return False


def read_csv(
    file_like: IO[bytes],
    expected_columns: frozenset[str],
    optional_columns: frozenset[str] = frozenset(),
    ignored: list[str] | None = None,
):
    """Decoded data rows, or the ``ParsedImport`` holding the whole-file errors.

    With ``ignored`` given, unknown columns are not an error: their names are appended to it.
    """
    text = decode_upload(file_like)
    if isinstance(text, ParsedImport):
        return text

    try:
        reader = csv.DictReader(io.StringIO(text), restkey=_EXTRA_CELLS_KEY)
        fieldnames = [HEADER_ALIASES.get(name, name) for name in reader.fieldnames or []]
        reader.fieldnames = fieldnames
        data_rows = list(reader)
    except csv.Error as exc:
        return _file_error(f"File is not valid CSV: {exc}")

    # DictReader keeps only the last of repeated columns, and a set would hide the repeat.
    file_errors = []
    dupes = sorted(name for name, count in Counter(fieldnames).items() if count > 1)
    if dupes:
        file_errors.append(f"Duplicate column(s): {', '.join(dupes)}")
    header = set(fieldnames)
    missing = sorted(expected_columns - header)
    extra = sorted(header - expected_columns - optional_columns)
    if ignored is not None:
        ignored.extend(extra)
        extra = []
    if missing:
        file_errors.append(f"Missing columns: {', '.join(missing)}")
    if extra:
        file_errors.append(f"Unexpected columns: {', '.join(extra)}")
    if file_errors:
        return _file_error(*file_errors)

    if len(data_rows) > MAX_ROWS:
        return _file_error(f"Too many rows ({len(data_rows)}). Max {MAX_ROWS} per import.")
    return data_rows


def summarize(rows: list[ParsedRow]) -> dict:
    counts = Counter(row.action for row in rows)
    return {action: counts[action] for action in ("create", "update", "error")}


def parse_teams_csv(file_like: IO[bytes], league: League) -> ParsedImport:
    ignored: list[str] = []
    data_rows = read_csv(
        file_like, EXPECTED_COLUMNS, _ALLOWED_COLUMNS - EXPECTED_COLUMNS, ignored=ignored
    )
    if isinstance(data_rows, ParsedImport):
        return data_rows
    # Unknown columns are left out, so a stray column cannot turn a contact line into a team.
    data_rows = [{k: v for k, v in raw.items() if k not in ignored} for raw in data_rows]
    rows = _validate_and_classify(data_rows, league)
    warnings = (
        [f"Ignored column(s) this import does not use: {', '.join(ignored)}."] if ignored else []
    )
    return ParsedImport(rows=rows, file_errors=[], summary=summarize(rows), file_warnings=warnings)


def _check_length(value, field_name, max_len, errors):
    if len(value) > max_len:
        errors[field_name] = f"Too long (max {max_len} characters)."


def _optional_non_negative_int(value: str, field_name: str, errors: dict, data: dict) -> None:
    if value == "":
        data[field_name] = None
        return
    try:
        parsed = int(value)
        if parsed < 0:
            raise ValueError
    except ValueError:
        errors[field_name] = f"Not a non-negative integer: {value!r}"
    else:
        data[field_name] = parsed


def _parse_row(raw: dict, row_number: int, kinds=None) -> ParsedRow:
    """Shape checks shared by create and update rows; create-only requirements come later."""
    errors: dict[str, str] = {}

    def cell(key: str) -> str:
        return (raw.get(key) or "").strip()

    if any((extra or "").strip() for extra in raw.get(_EXTRA_CELLS_KEY) or []):
        errors["__all__"] = "Row has extra cells beyond the header columns."

    data = {
        "name": cell("name"),
        "mentor_name": cell("mentor_name"),
        "mentor_email": cell("mentor_email"),
        "members": cell("members"),
    }
    if not data["name"]:
        errors["name"] = "Required."
    _check_length(data["name"], "name", 120, errors)

    country = cell("country")
    country_region = region_for_country(country) if country else None

    # Like the other optional cells, blank leaves an existing team's value alone.
    if cell("organizations"):
        organizations = split_organizations(cell("organizations"))
        try:
            validate_organizations(organizations)
        except ValidationError as exc:
            errors["organizations"] = exc.messages[0]
        else:
            data["organizations"] = organizations
    if cell("regions"):
        try:
            regions = parse_regions(cell("regions"))
            validate_regions(regions)
        except ValueError as exc:
            errors["regions"] = (
                f"Not an RCJ region: {exc.args[0]!r}. Use region names or codes separated by "
                '";", e.g. Germany; new-zealand.'
            )
        except ValidationError as exc:
            errors["regions"] = exc.messages[0]
        else:
            data["regions"] = regions

    _optional_non_negative_int(cell("seed"), "seed", errors, data)
    _optional_non_negative_int(cell("start_number"), "start_number", errors, data)
    _check_length(data["mentor_name"], "mentor_name", 200, errors)
    if data["mentor_email"]:
        try:
            _email_validator(data["mentor_email"])
        except ValidationError:
            errors["mentor_email"] = f"Not a valid email: {data['mentor_email']!r}"
    _check_length(data["members"], "members", 4000, errors)
    if cell("contacts"):
        try:
            data["contacts"] = parse_contact_lines(cell("contacts"), kinds)
        except ValidationError as exc:
            errors["contacts"] = "; ".join(exc.messages)

    warnings = {}
    if country:
        if "regions" in data:
            warnings["country"] = f"Country {country!r} ignored: the regions column decides."
        elif country_region is not None:
            data["regions"] = [country_region]
        else:
            warnings["country"] = (
                f"Country {country!r} is not in any RCJ region and was ignored. "
                "Add the team's regions in the regions column."
            )

    return ParsedRow(
        row_number=row_number,
        action="error" if errors else "create",
        data=data,
        errors=errors,
        warnings=warnings,
        contacts=list(data.get("contacts", [])),
    )


def _flag_duplicates(rows: list[ParsedRow], key: str, message) -> None:
    """Mark every non-error row that shares a non-null ``data[key]`` with another row."""
    groups: dict = {}
    for row in rows:
        value = row.data.get(key)
        if row.action != "error" and value is not None:
            groups.setdefault(value, []).append(row)
    for value, dup_rows in groups.items():
        if len(dup_rows) < 2:
            continue
        for row in dup_rows:
            others = ", ".join(str(r.row_number) for r in dup_rows if r is not row)
            row.action = "error"
            row.errors[key] = message(value, others)


def _is_blank(value) -> bool:
    """``value`` is one cell, or the list of cells beyond the header width."""
    if isinstance(value, list):
        return all(_is_blank(item) for item in value)
    return not (value or "").strip()


def _add_line_contact(row: ParsedRow, entered: dict, team_contacts: list[dict], kinds=None) -> None:
    """Add the contact on ``row`` to its team's list, or record why it can't be added."""
    try:
        contact = clean_contact(**entered, kinds=kinds)
    except ValidationError as exc:
        row.contacts.append(entered)
        row.errors["contact"] = exc.messages[0]
    else:
        row.contacts.append(contact)
        if any(c["email"] == contact["email"] for c in team_contacts):
            row.errors["contact"] = f"duplicate email {contact['email']} for this team."
        else:
            team_contacts.append(contact)
    if row.errors:
        row.action = "error"


def _parse_lines(data_rows, kinds=None) -> list[ParsedRow]:
    """A line with blank team columns adds its contact to the nearest team row above it.

    A team's contact lines replace its contacts, like a filled ``contacts`` cell.
    """
    rows: list[ParsedRow] = []
    teams: list[tuple[ParsedRow, list[dict]]] = []
    for row_number, raw in enumerate(data_rows, start=2):
        entered = {
            key.removeprefix("contact_"): (raw.get(key) or "").strip() for key in CONTACT_COLUMNS
        }
        if not all(_is_blank(value) for key, value in raw.items() if key not in CONTACT_COLUMNS):
            row = _parse_row(raw, row_number, kinds)
            teams.append((row, []))
        elif not any(entered.values()):
            row = ParsedRow(row_number, "error", {"name": ""})
            row.errors["__all__"] = "Row has neither team nor contact data."
        elif not teams:
            row = ParsedRow(row_number, "error", {"name": ""})
            row.contacts.append(entered)
            row.errors["__all__"] = "Contact line before any team row."
        else:
            row = ParsedRow(row_number, "contact", {"team": teams[-1][0].data["name"]})
        rows.append(row)
        if any(entered.values()) and teams:
            _add_line_contact(row, entered, teams[-1][1], kinds)

    for team, contacts in teams:
        if not contacts:
            continue
        if "contacts" in team.data or "contacts" in team.errors:
            team.errors["contacts"] = "Use the contacts cell or contact lines, not both."
        elif len(contacts) > MAX_CONTACTS:
            team.errors["contacts"] = f"At most {MAX_CONTACTS} contacts per team."
        else:
            team.data["contacts"] = contacts
        if team.errors:
            team.action = "error"
    return rows


def _validate_and_classify(data_rows, league):
    """Order matters: classify before create-only checks so blank cells mean "leave alone"."""
    rows = _parse_lines(data_rows, contact_kinds.keys_of(league.tournament))

    # Rows with non-name shape errors still get classified (and keep the pk).
    classifiable = [r for r in rows if r.data.get("name") and "name" not in r.errors]
    if classifiable:
        names = [r.data["name"] for r in classifiable]
        existing = {t.name: t.pk for t in league.teams.filter(name__in=names).only("pk", "name")}
        for row in classifiable:
            row.existing_pk = existing.get(row.data["name"])
            if row.existing_pk is not None and row.action == "create":
                row.action = "update"

    _flag_duplicates(rows, "name", lambda _, others: f"Duplicate of row(s) {others} in this file.")
    _flag_duplicates(
        rows,
        "start_number",
        lambda sn, others: f"Duplicate start_number {sn} with row(s) {others} in this file.",
    )
    return rows
