"""Pure (no writes, no request) parser for the bulk team-import CSV."""

from __future__ import annotations

from typing import IO

from django.core.exceptions import ValidationError

from core.affiliation import clean_name
from core.importing import (
    ParsedImport,
    ParsedRow,
    check_email,
    check_length,
    csv_text,
    flag_same,
    read_affiliations,
    read_table,
    row_errors,
    summarize,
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

# Contact lines under a team row, a team without contacts (keeps its contacts on update) and the
# legacy mentor columns.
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


def parse_teams_csv(upload: IO[bytes], league: League) -> ParsedImport:
    # Unknown columns are left out, so a stray column cannot turn a contact line into a team.
    table = read_table(
        upload, ["name"], _ALLOWED_COLUMNS, aliases=HEADER_ALIASES, ignore_unknown=True
    )
    rows = _validate_and_classify(table.rows, league)
    warnings = []
    if table.ignored:
        names = ", ".join(table.ignored)
        warnings.append(f"Ignored column(s) this import does not use: {names}.")
    return ParsedImport(rows=rows, summary=summarize(rows), file_warnings=warnings)


def example_csv(newline: str = "\r\n") -> str:
    """Every column, filled in the ways a file can use them; it previews cleanly in any league."""
    return csv_text(COLUMNS, _EXAMPLE_ROWS, newline)


def minimal_csv() -> str:
    """The smallest useful file: a name, and optionally a school or club and a contact."""
    return csv_text(
        ("name", "organizations", "contact_kind", "contact_name", "contact_email"),
        [
            {
                "name": "Robo Wölfe",
                "organizations": "Gymnasium Nord",
                "contact_kind": "mentor",
                "contact_name": "Jürgen Müller",
                "contact_email": "juergen.mueller@example.org",
            },
            {"name": "Žilina Bots", "organizations": "Gymnázium Žilina"},
        ],
        "\n",
    )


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
    errors = row_errors(raw)

    def cell(key: str) -> str:
        return (raw.get(key) or "").strip()

    data = {
        "name": clean_name(cell("name")),
        "mentor_name": clean_name(cell("mentor_name")),
        "mentor_email": cell("mentor_email"),
        "members": cell("members"),
    }
    if not data["name"]:
        errors["name"] = "Required."
    check_length(data["name"], "name", 120, errors)

    country = cell("country")
    country_region = region_for_country(country) if country else None

    # Like the other optional cells, blank leaves an existing team's value alone.
    affiliations = {key: cell(key) for key in AFFILIATION_COLUMNS if cell(key)}
    read_affiliations(affiliations, data, errors)

    _optional_non_negative_int(cell("seed"), "seed", errors, data)
    _optional_non_negative_int(cell("start_number"), "start_number", errors, data)
    check_length(data["mentor_name"], "mentor_name", 200, errors)
    check_email(data["mentor_email"], "mentor_email", errors)
    check_length(data["members"], "members", 4000, errors)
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
        row_number,
        "create",
        data,
        errors=errors,
        warnings=warnings,
        contacts=list(data.get("contacts", [])),
    )


def _add_line_contact(row: ParsedRow, entered: dict, team_contacts: list[dict], kinds=None) -> None:
    """Add the contact on ``row`` to its team's list, or record why it can't be added."""
    try:
        contact = clean_contact(**entered, kinds=kinds)
    except ValidationError as exc:
        row.contacts.append(entered)
        row.refuse("contact", exc.messages[0])
    else:
        row.contacts.append(contact)
        if any(c["email"] == contact["email"] for c in team_contacts):
            row.refuse("contact", f"duplicate email {contact['email']} for this team.")
        else:
            team_contacts.append(contact)


def _parse_lines(data_rows, kinds=None) -> list[ParsedRow]:
    """A line with blank team columns adds its contact to the nearest team row above it.

    A team's contact lines replace its contacts, like a filled ``contacts`` cell.
    """
    rows: list[ParsedRow] = []
    teams: list[tuple[ParsedRow, list[dict]]] = []
    for row_number, raw in data_rows:
        entered = {
            key.removeprefix("contact_"): (raw.get(key) or "").strip() for key in CONTACT_COLUMNS
        }
        if any(value.strip() for key, value in raw.items() if key not in CONTACT_COLUMNS):
            row = _parse_row(raw, row_number, kinds)
            teams.append((row, []))
        elif not any(entered.values()):
            row = ParsedRow(row_number, "error", {"name": ""})
            row.refuse("__all__", "Row has neither team nor contact data.")
        elif not teams:
            row = ParsedRow(row_number, "error", {"name": ""})
            row.contacts.append(entered)
            row.refuse("__all__", "Contact line before any team row.")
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
        existing: dict[str, list[int]] = {}
        for pk, name in league.teams.values_list("pk", "name"):
            existing.setdefault(clean_name(name), []).append(pk)
        for row in classifiable:
            matches = existing.get(row.data["name"], [])
            if len(matches) > 1:
                row.refuse(
                    "name",
                    f"{len(matches)} teams in this league are already named {row.data['name']}; "
                    "rename or delete the extras first.",
                )
            elif matches:
                row.existing_pk = matches[0]
                if row.action == "create":
                    row.action = "update"

    flag_same(
        rows,
        lambda row: [row.data["name"]] if "name" in row.data else [],
        "name",
        lambda row, others: f"Duplicate of row(s) {others} in this file.",
    )
    flag_same(
        rows,
        lambda row: [row.data["start_number"]] if row.data.get("start_number") is not None else [],
        "start_number",
        lambda row, others: (
            f"Duplicate start_number {row.data['start_number']} with row(s) {others} in this file."
        ),
    )
    return rows
