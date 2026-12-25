"""Pure (no writes, no request) parser for the bulk referee-import CSV / JSON file."""

from __future__ import annotations

import datetime
import re
import zoneinfo
from collections import defaultdict
from decimal import Decimal
from typing import IO

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db.models import prefetch_related_objects

from core.affiliation import clean_name, name_key, region_name
from core.csv_safe import csv_safe, csv_unsafe
from core.importing import (
    ParsedImport,
    ParsedRow,
    check_length,
    csv_text,
    flag_same,
    read_affiliations,
    read_table,
    row_errors,
    summarize,
)
from core.models import League, Team
from core.notifications.optin import has_active_optin, has_opted_out
from core.people.availability import format_window
from core.people.service import new_referee_joins, referee_email_holder
from soccer.models import Referee
from soccer.referees.assignments import scheduled_assignments_against
from soccer.referees.eligibility import assignment_problems
from soccer.referees.windows import (
    tournament_windows,
    window_warning,
    windows_from_iso,
    windows_to_iso,
)

COLUMNS = (
    "first_name",
    "last_name",
    "active",
    "experience",
    "past_events",
    "organizations",
    "regions",
    "eligible_leagues",
    "available_windows",
    "cannot_host",
    "login_email",
    "notify_consent",
)
#: Columns old files still carry: accepted so they import, ignored, and warned about.
LEGACY_COLUMNS = ("position",)
LEGACY_POSITION_WARNING = "The Position (priority) column is no longer used and was ignored."
REQUIRED_COLUMNS = ("first_name", "last_name")
#: Row actions, in summary order. "unchanged" is an existing referee the file leaves as is.
ACTIONS = ("create", "update", "unchanged", "error")

_NAME_MAX_LENGTH = 100
_PAST_EVENTS_MAX = 32_767  # PositiveSmallIntegerField ceiling
_TRUE = frozenset({"true", "yes", "y", "1"})
_FALSE = frozenset({"false", "no", "n", "0"})

# Values for a create row whose file has no such column; all JSON-safe for the session.
_DEFAULTS = {
    "active": True,
    "experience": None,
    "past_events": None,
    "organizations": [],
    "regions": [],
    "league_ids": [],
    "windows": [],
    "conflict_team_ids": [],
}


def full_name(data: dict) -> str:
    return f"{data['first_name']} {data['last_name']}".strip()


def parse_referee_file(upload: IO[bytes], filename: str, tournament) -> ParsedImport:
    """``.json`` is an array of objects keyed like the CSV header; anything else is CSV."""
    try:
        tz = zoneinfo.ZoneInfo(tournament.timezone)
    except zoneinfo.ZoneInfoNotFoundError, ValueError:
        raise ValidationError(
            f"Tournament timezone {tournament.timezone!r} is not a valid IANA zone."
        ) from None
    table = read_table(
        upload,
        REQUIRED_COLUMNS,
        (*COLUMNS, *LEGACY_COLUMNS),
        aliases={"region": "regions"},  # the single-region column of older files
        is_json=filename.lower().endswith(".json"),
    )
    records = [(n, raw) for n, raw in table.rows if any(map(_text, raw.values()))]
    if not records:
        raise ValidationError("The file has no referee rows.")
    columns = frozenset(table.columns) - set(LEGACY_COLUMNS)
    rows = _validate_and_classify(records, columns, tournament, tz)
    return ParsedImport(
        rows=rows,
        summary=summarize(rows, ACTIONS),
        columns=columns,
        file_warnings=[LEGACY_POSITION_WARNING] if "position" in table.columns else [],
    )


def csv_template(tournament) -> str:
    """The header and two example rows that preview cleanly here: this tournament's own league
    codes and a window on its first day (a second one on day two when the tournament has one)."""
    leagues = list(tournament.leagues.order_by("order", "abbrev"))
    soccer = [league for league in leagues if league.league_type == League.Type.SOCCER]
    codes = [league.abbrev for league in soccer or leagues]
    day_one = tournament.start_date
    windows = [f"{day_one:%Y-%m-%d} 09:00-17:00"]
    if tournament.end_date > day_one:
        windows.append(f"{day_one + datetime.timedelta(days=1):%Y-%m-%d} 09:00-12:00")
    # League codes are host-typed; everything else here is a literal or a date.
    mia = {
        "first_name": "Mia",
        "last_name": "Schulz",
        "active": "yes",
        "experience": "3.5",
        "past_events": "4",
        "organizations": "Gymnasium Nord; Robo Club Zilina",
        "regions": "Slovakia",
        "eligible_leagues": csv_safe(", ".join(codes[:2])),
        "available_windows": "; ".join(windows),
    }
    tim = {
        "first_name": "Tim",
        "last_name": "Roth",
        "active": "yes",
        "eligible_leagues": csv_safe(", ".join(codes[:1])),
    }
    return csv_text(COLUMNS, [mia, tim])


def _text(value) -> str:
    """One cell as stripped text; JSON lists and booleans read like their CSV spellings."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, list):
        return "; ".join(_text(v) for v in value)
    return csv_unsafe(str(value).strip())


def _split(text: str, separators: str) -> list[str]:
    return [part.strip() for part in re.split(f"[{separators}]", text) if part.strip()]


class _Lookups:
    """Tournament-wide league / team tables, each loaded with a single query."""

    def __init__(self, tournament):
        self.tournament = tournament
        self.abbrev_by_id = dict(
            League.objects.filter(tournament=tournament).values_list("pk", "abbrev")
        )
        self.by_code = {code.casefold(): pk for pk, code in self.abbrev_by_id.items()}
        self.team_label: dict[int, str] = {}
        self.teams_by_name: dict[str, list[tuple[int, str]]] = defaultdict(list)
        for pk, name, abbrev in Team.objects.filter(league__tournament=tournament).values_list(
            "pk", "name", "league__abbrev"
        ):
            self.team_label[pk] = f"{name} ({abbrev})"
            self.teams_by_name[name_key(name)].append((pk, abbrev))


def _parse_leagues(text: str, lookups: _Lookups, errors: dict, data: dict) -> None:
    ids, unknown = [], []
    # Codes never contain spaces, so "IR VIS", "IR, VIS" and "IR;VIS" all read alike.
    for code in _split(text, r";,\s"):
        pk = lookups.by_code.get(code.casefold())
        if pk is None:
            unknown.append(code)
        elif pk not in ids:
            ids.append(pk)
    if unknown:
        valid = ", ".join(sorted(lookups.abbrev_by_id.values())) or "no leagues yet"
        errors["eligible_leagues"] = "; ".join(
            f'unknown league "{code}". This tournament has {valid}' for code in unknown
        )
    else:
        data["league_ids"] = ids


def _team_names(text: str, lookups: _Lookups) -> list[str]:
    """Split on ``;`` and ``,``, but a piece that already is a team name stays whole.

    The whole cell is tried first, then each ``;`` piece, so "Bots, Inc" survives.
    """

    def is_team(name: str) -> bool:
        return name_key(name) in lookups.teams_by_name

    if is_team(text):
        return [text]
    names = []
    for piece in _split(text, ";"):
        names.extend([piece] if is_team(piece) else _split(piece, ","))
    return names


def _parse_teams(text: str, lookups: _Lookups, errors: dict, data: dict) -> None:
    ids, problems = [], []
    for name in _team_names(text, lookups):
        matches = lookups.teams_by_name.get(name_key(name), [])
        if not matches:
            problems.append(f'unknown team "{name}"')
        elif len(matches) > 1:
            where = ", ".join(sorted(abbrev for _, abbrev in matches))
            problems.append(f'ambiguous team "{name}": found in {where}')
        elif matches[0][0] not in ids:
            ids.append(matches[0][0])
    if problems:
        errors["cannot_host"] = "; ".join(problems)
    else:
        data["conflict_team_ids"] = ids


def _parse_experience(text: str, errors: dict, data: dict) -> None:
    """0 to 5 with at most one decimal place; ``.`` or ``,`` as the separator."""
    if not text:
        data["experience"] = None
        return
    try:
        value = Decimal(text.replace(",", "."))
        if not value.is_finite() or value != value.quantize(Decimal("0.1")):
            raise ValueError
        if not 0 <= value <= 5:
            raise ValueError
    except ValueError, ArithmeticError:
        errors["experience"] = f"Not a level from 0 to 5 with at most one decimal: {text!r}"
    else:
        # A string in ``data``: the preview rows are stored in the JSON session.
        data["experience"] = str(value.quantize(Decimal("0.1")))


def _parse_past_events(text: str, errors: dict, data: dict) -> None:
    if not text:
        data["past_events"] = None
        return
    try:
        value = int(text)
        if not 0 <= value <= _PAST_EVENTS_MAX:
            raise ValueError
    except ValueError:
        errors["past_events"] = f"Not a whole number of past tournaments: {text!r}"
    else:
        data["past_events"] = value


def _parse_row(raw: dict, row_number: int, present, lookups: _Lookups, tz) -> ParsedRow:
    """Shape checks shared by create and update rows. Absent columns set no ``data`` key."""
    errors = row_errors(raw)
    data: dict = {}

    def cell(key: str) -> str:
        return _text(raw.get(key))

    def yes_no(key: str, blank: bool) -> None:
        value = cell(key).casefold()
        if value and value not in _TRUE | _FALSE:
            errors[key] = f"Not a yes/no value: {cell(key)!r}"
        else:
            data[key] = value in _TRUE if value else blank

    for key in REQUIRED_COLUMNS:
        data[key] = clean_name(cell(key))
        if not data[key]:
            errors[key] = "Required."
        check_length(data[key], key, _NAME_MAX_LENGTH, errors)
    if "active" in present:
        yes_no("active", blank=True)
    if "experience" in present:
        _parse_experience(cell("experience"), errors, data)
    if "past_events" in present:
        _parse_past_events(cell("past_events"), errors, data)
    read_affiliations(
        {key: cell(key) for key in ("organizations", "regions") if key in present}, data, errors
    )
    if "eligible_leagues" in present:
        _parse_leagues(cell("eligible_leagues"), lookups, errors, data)
    warnings: dict[str, str] = {}
    if "available_windows" in present:
        try:
            windows = tournament_windows(cell("available_windows"), lookups.tournament, tz)
        except ValueError as exc:
            errors["available_windows"] = str(exc)
        else:
            data["windows"] = windows_to_iso(windows)
            if warning := window_warning(full_name(data), windows, tz):
                warnings["available_windows"] = warning
    if "cannot_host" in present:
        _parse_teams(cell("cannot_host"), lookups, errors, data)
    if "login_email" in present:
        data["login_email"] = cell("login_email").lower()
        try:
            if data["login_email"]:
                validate_email(data["login_email"])
        except ValidationError:
            errors["login_email"] = f"Not an email address: {cell('login_email')!r}"
            del data["login_email"]
    if "notify_consent" in present:
        yes_no("notify_consent", blank=False)
    return ParsedRow(row_number, "create", data, errors=errors, warnings=warnings)


def _validate_and_classify(records, present, tournament, tz) -> list[ParsedRow]:
    """Order matters: classify, flag duplicates, then fill in defaults / carried values."""
    lookups = _Lookups(tournament)
    rows = [_parse_row(raw, row_number, present, lookups, tz) for row_number, raw in records]

    named = [r for r in rows if not ({"first_name", "last_name"} & r.errors.keys())]
    existing_by_name: dict[str, list[Referee]] = defaultdict(list)
    if named:
        for referee in Referee.objects.filter(tournament=tournament).select_related("person__user"):
            existing_by_name[name_key(referee.person.full_name)].append(referee)
    existing: dict[int, Referee] = {}
    for row in named:
        matches = existing_by_name.get(name_key(full_name(row.data)), [])
        if len(matches) > 1:
            row.refuse(
                "name",
                f"{len(matches)} referees in this tournament are already named "
                f"{full_name(row.data)}; rename or delete the extras first.",
            )
        elif matches:
            row.existing_pk = matches[0].pk
            existing[matches[0].pk] = matches[0]
            if row.action == "create":
                row.action = "update"
    flag_same(
        named,
        lambda row: [name_key(full_name(row.data))],
        "name",
        lambda row, others: f"Duplicate of row(s) {others} in this file.",
    )
    _check_login_emails(rows, existing, tournament)

    prefetch_related_objects(
        [existing[row.existing_pk] for row in rows if row.action == "update"],
        "league_eligibilities",
        "person__availability",
        "conflicts",
    )
    for row in rows:
        if row.action == "create":
            for key, default in _DEFAULTS.items():
                row.data.setdefault(key, list(default) if isinstance(default, list) else default)
            _check_notify_consent(row, tournament)
            if "available_windows" in present:
                _warn_replaced_windows(row, tournament, tz)
        elif row.action == "update":
            _fill_from_existing(row, existing[row.existing_pk], lookups, tz)
            if not row.diff:
                row.action = "unchanged"

    changed = [(row, existing[row.existing_pk]) for row in rows if row.action == "update"]
    problems = assignment_problems(
        {referee: new_terms(row.data, present) for row, referee in changed}
    )
    for row, referee in changed:
        if broken := problems[referee]:
            row.refuse(
                "assignments", "; ".join(p for messages in broken.values() for p in messages)
            )
            continue
        # The conflict rule of ``soccer.referees.assignments``: a new conflict with a team of a
        # match still to play unassigns, after a confirmation.
        added = set(row.data["conflict_team_ids"]) - {c.team_id for c in referee.conflicts.all()}
        if matches := scheduled_assignments_against(referee, added):
            row.data["unassign_match_ids"] = [match.pk for match in matches]
            # Listed again in the preview's confirm box, which the import needs ticked.
            row.data["unassign_matches"] = _unassign_lines(matches, added)
            row.warnings["unassign"] = _unassign_text(row.data["unassign_matches"])
    return rows


def new_terms(data: dict, columns) -> dict:
    """What a row changes of the terms ``assignment_problems`` checks: the columns it has."""
    terms = {}
    if "active" in columns:
        terms["active"] = data["active"]
    if "eligible_leagues" in columns:
        terms["league_ids"] = data["league_ids"]
    if "available_windows" in columns:
        terms["windows"] = windows_from_iso(data["windows"])
    return terms


def _warn_replaced_windows(row: ParsedRow, tournament, tz) -> None:
    """A create row that joins a person already here (by e-mail or sign-in account, else name)
    replaces the windows that person gave on their application: say so. No assignment check is
    needed: a person without a referee add-on has no matches."""
    email = (row.data.get("login_email") or "").strip()
    account = get_user_model().objects.filter(email__iexact=email).first() if email else None
    _kind, person, _by_name = new_referee_joins(
        tournament, email, account, row.data["first_name"], row.data["last_name"]
    )
    if person is None:
        return
    have = sorted((r.starts_at, r.ends_at) for r in person.availability.all())
    wanted = sorted(windows_from_iso(row.data.get("windows", [])))
    if have and have != wanted:
        before = "; ".join(format_window(start, end, tz) for start, end in have)
        after = "the file's windows replace it" if wanted else "all their windows are removed"
        row.warnings["replaced_windows"] = (
            f"Joins {person.full_name}, who already gave availability ({before}): {after}."
        )


def _unassign_lines(matches, added: set[int]) -> list[dict]:
    """``[{"match": code, "teams": "A and B"}]``: each match and its teams the row adds as
    a conflict (JSON-safe, for the stash)."""
    lines = []
    for match in matches:
        names = [
            team.name
            for team in (match.home_team, match.away_team)
            if team is not None and team.pk in added
        ]
        lines.append({"match": match.code, "teams": " and ".join(names)})
    return lines


def _unassign_text(lines) -> str:
    parts = [f"{line['match']} (conflict with {line['teams']})" for line in lines]
    return "from " + ", ".join(parts) + " when imported"


def _fill_from_existing(row: ParsedRow, referee: Referee, lookups: _Lookups, tz) -> None:
    """Carry over values for columns the file lacks; diff the ones it replaces."""
    data, person = row.data, referee.person
    stored = {
        "login_email": referee_email(referee),
        "active": referee.active,
        "experience": _level_text(referee.experience_level),
        "past_events": referee.past_events,
        "organizations": list(referee.organizations),
        "regions": list(referee.regions),
        "league_ids": sorted(e.league_id for e in referee.league_eligibilities.all()),
        "windows": windows_to_iso(
            sorted(
                (w.starts_at.astimezone(tz), w.ends_at.astimezone(tz))
                for w in person.availability.all()
            )
        ),
        "conflict_team_ids": sorted(c.team_id for c in referee.conflicts.all()),
    }
    for key, value in stored.items():
        data.setdefault(key, value)

    def compare(column: str, show, *, key: str = "", read=lambda value: value) -> None:
        key = key or column
        before, after = read(stored[key]), read(data[key])
        if before != after:
            row.diff[column] = f"{show(before)} → {show(after)}"

    def listed(items) -> str:
        return ", ".join(sorted(items)) or "(none)"

    compare("login_email", lambda email: email or "none")
    if "login_email" in row.diff and not data["login_email"] and person.user_id is not None:
        data["unlinks_account"] = True
    old_name = person.full_name.strip()
    if (data["first_name"], data["last_name"]) != (person.first_name, person.last_name):
        if full_name(data) == old_name:  # a word moved between first and last name
            old_name = f"{person.first_name} / {person.last_name}"
            row.diff["name"] = f"{old_name} → {data['first_name']} / {data['last_name']}"
        else:
            row.diff["name"] = f"{old_name} → {full_name(data)}"
    compare("active", lambda active: "yes" if active else "no")
    compare("experience", _or_none)
    compare("past_events", _or_none)
    compare("organizations", _list_text)
    compare("regions", lambda codes: _list_text(map(region_name, codes)))
    compare(
        "eligible_leagues",
        lambda ids: listed(lookups.abbrev_by_id[pk] for pk in ids),
        key="league_ids",
        read=set,
    )
    # Sorted, not a set: a window stored twice by hand must still count as a change.
    compare(
        "available_windows",
        lambda windows: ", ".join(format_window(*window, tz) for window in windows) or "(none)",
        key="windows",
        read=lambda pairs: sorted(windows_from_iso(pairs)),
    )
    compare(
        "cannot_host",
        lambda ids: listed(lookups.team_label.get(pk, f"team #{pk}") for pk in ids),
        key="conflict_team_ids",
        read=set,
    )
    _check_notify_consent(row, lookups.tournament)


def _check_login_emails(rows, existing: dict, tournament) -> None:
    """A login email must be unique in the file and in the tournament (the form's rules,
    ``core.people.service.referee_email_holder``)."""
    given = [r for r in rows if r.action != "error" and r.data.get("login_email")]
    if not given:
        return
    accounts = {
        user.email.lower(): user
        for user in get_user_model().objects.filter(
            email__in={row.data["login_email"] for row in given}
        )
    }
    flag_same(
        given,
        lambda row: [row.data["login_email"]],
        "login_email",
        lambda row, others: f"Also the sign-in email of row(s) {others} in this file.",
    )
    for row in given:
        if row.action == "error":
            continue
        own = existing.get(row.existing_pk)
        kind, _other = referee_email_holder(
            tournament,
            row.data["login_email"],
            accounts.get(row.data["login_email"]),
            person_id=own.person_id if own else None,
            new=own is None,
        )
        if kind in HOLDER_ERRORS:
            row.refuse("login_email", HOLDER_ERRORS[kind])


#: Why a row's sign-in email is refused (``core.people.service.referee_email_holder``).
HOLDER_ERRORS = {
    "referee_email": "Already the sign-in email of another referee here.",
    "referee_account": "That account is already linked to another referee.",
    "person": "Another person here already uses that email or its sign-in account.",
}


def referee_email(referee: Referee) -> str:
    """The address schedule emails go to: the linked account's, else the person's email."""
    person = referee.person
    return (person.user.email if person.user_id else person.email or "").strip().lower()


def _check_notify_consent(row: ParsedRow, tournament) -> None:
    """A "yes" in the consent column records the referee's agreement to schedule emails.

    It works on the row's login email (the file's column, else the stored one); without one the
    consent cannot be recorded and the row says so. A "no" or blank cell changes nothing
    (the referee, or a host on the form, switches emails off).
    """
    if not row.data.get("notify_consent"):
        return
    email = row.data.get("login_email") or ""
    if not email:
        row.warnings["notify_consent"] = (
            "Schedule emails not switched on: this referee has no sign-in email yet."
        )
        row.data["notify_consent"] = False
        return
    if has_opted_out(tournament, email):
        # Only the host can switch emails back on, on the person's page (never by a re-import).
        row.warnings["notify_consent"] = (
            "Schedule emails not switched on: this address opted out. Only organizers can switch "
            "them on again, on the referee's page."
        )
        row.data["notify_consent"] = False
        return
    if not has_active_optin(tournament, email):
        row.diff["notify_consent"] = "no → yes (schedule emails)"


def _level_text(level) -> str | None:
    """A stored level as the JSON-safe text ``_parse_experience`` produces."""
    return None if level is None else str(level.quantize(Decimal("0.1")))


def _list_text(items) -> str:
    return "; ".join(items) or "(none)"


def _or_none(value) -> str:
    return "(none)" if value is None else str(value)
