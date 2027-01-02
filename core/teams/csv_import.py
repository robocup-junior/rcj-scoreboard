"""Pure (no writes, no request) parser for the bulk team-import CSV."""

from __future__ import annotations

from typing import IO

from django.core.exceptions import ValidationError
from django.utils.translation import gettext as _

from core.csv_io import (
    EXTRA_CELLS_KEY,
    ParsedImport,
    ParsedRow,
    check_length,
    email_validator,
    read_csv,
    summarize,
    validate_organizations_cell,
    validate_regions_cell,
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


def parse_teams_csv(file_like: IO[bytes], league: League) -> ParsedImport:
    ignored: list[str] = []
    data_rows = read_csv(
        file_like,
        EXPECTED_COLUMNS,
        _ALLOWED_COLUMNS - EXPECTED_COLUMNS,
        aliases=HEADER_ALIASES,
        ignored=ignored,
    )
    if isinstance(data_rows, ParsedImport):
        return data_rows
    # Unknown columns are left out, so a stray column cannot turn a contact line into a team.
    data_rows = [{k: v for k, v in raw.items() if k not in ignored} for raw in data_rows]
    rows = _validate_and_classify(data_rows, league)
    warnings = []
    if ignored:
        warnings.append(
            _("Ignored column(s) this import does not use: %(columns)s.")
            % {"columns": ", ".join(ignored)}
        )
    return ParsedImport(rows=rows, file_errors=[], summary=summarize(rows), file_warnings=warnings)


def _optional_non_negative_int(value: str, field_name: str, errors: dict, data: dict) -> None:
    if value == "":
        data[field_name] = None
        return
    try:
        parsed = int(value)
        if parsed < 0:
            raise ValueError
    except ValueError:
        errors[field_name] = _("Not a non-negative integer: %(value)s") % {"value": repr(value)}
    else:
        data[field_name] = parsed


def _parse_row(raw: dict, row_number: int, kinds=None) -> ParsedRow:
    """Shape checks shared by create and update rows; create-only requirements come later."""
    errors: dict[str, str] = {}

    def cell(key: str) -> str:
        return (raw.get(key) or "").strip()

    if any((extra or "").strip() for extra in raw.get(EXTRA_CELLS_KEY) or []):
        errors["__all__"] = _("Row has extra cells beyond the header columns.")

    data = {
        "name": cell("name"),
        "mentor_name": cell("mentor_name"),
        "mentor_email": cell("mentor_email"),
        "members": cell("members"),
    }
    if not data["name"]:
        errors["name"] = _("Required.")
    check_length(data["name"], "name", 120, errors)

    country = cell("country")
    country_region = region_for_country(country) if country else None

    # Like the other optional cells, blank leaves an existing team's value alone.
    if cell("organizations"):
        validate_organizations_cell(cell("organizations"), errors, data)
    if cell("regions"):
        validate_regions_cell(cell("regions"), errors, data)

    _optional_non_negative_int(cell("seed"), "seed", errors, data)
    _optional_non_negative_int(cell("start_number"), "start_number", errors, data)
    check_length(data["mentor_name"], "mentor_name", 200, errors)
    if data["mentor_email"]:
        try:
            email_validator(data["mentor_email"])
        except ValidationError:
            errors["mentor_email"] = _("Not a valid email: %(value)s") % {
                "value": repr(data["mentor_email"])
            }
    check_length(data["members"], "members", 4000, errors)
    if cell("contacts"):
        try:
            data["contacts"] = parse_contact_lines(cell("contacts"), kinds)
        except ValidationError as exc:
            errors["contacts"] = "; ".join(exc.messages)

    warnings = {}
    if country:
        if "regions" in data:
            warnings["country"] = _("Country %(country)s ignored: the regions column decides.") % {
                "country": repr(country)
            }
        elif country_region is not None:
            data["regions"] = [country_region]
        else:
            warnings["country"] = _(
                "Country %(country)s is not in any RCJ region and was ignored. "
                "Add the team's regions in the regions column."
            ) % {"country": repr(country)}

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
            row.errors["contact"] = _("duplicate email %(email)s for this team.") % {
                "email": contact["email"]
            }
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
            row.errors["__all__"] = _("Row has neither team nor contact data.")
        elif not teams:
            row = ParsedRow(row_number, "error", {"name": ""})
            row.contacts.append(entered)
            row.errors["__all__"] = _("Contact line before any team row.")
        else:
            row = ParsedRow(row_number, "contact", {"team": teams[-1][0].data["name"]})
        rows.append(row)
        if any(entered.values()) and teams:
            _add_line_contact(row, entered, teams[-1][1], kinds)

    for team, contacts in teams:
        if not contacts:
            continue
        if "contacts" in team.data or "contacts" in team.errors:
            team.errors["contacts"] = _("Use the contacts cell or contact lines, not both.")
        elif len(contacts) > MAX_CONTACTS:
            team.errors["contacts"] = _("At most %(max)s contacts per team.") % {
                "max": MAX_CONTACTS
            }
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

    _flag_duplicates(
        rows,
        "name",
        lambda _name, others: _("Duplicate of row(s) %(rows)s in this file.") % {"rows": others},
    )
    _flag_duplicates(
        rows,
        "start_number",
        lambda number, others: (
            _("Duplicate start_number %(number)s with row(s) %(rows)s in this file.")
            % {"number": number, "rows": others}
        ),
    )
    return rows
