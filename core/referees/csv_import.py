"""Pure (no writes, no request) parser for the bulk referee-import CSV / JSON file."""

from __future__ import annotations

import csv
import datetime
import io
import json
import re
import unicodedata
import zoneinfo
from collections import Counter, defaultdict
from decimal import Decimal
from typing import IO

from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.utils.translation import gettext

from core.affiliation import (
    name_key,
    parse_regions,
    region_name,
    split_organizations,
    validate_organizations,
    validate_regions,
)
from core.csv_safe import csv_unsafe
from core.models import League, PersonAvailability, Team
from core.notifications.wording import fmt_when
from core.people.availability import check_window_in_tournament, format_window
from core.people.service import new_referee_joins, referee_email_holder
from core.teams.csv_import import (
    _EXTRA_CELLS_KEY,
    JSON_NUL_ERROR,
    MAX_ROWS,
    NUL_ERROR,
    ParsedImport,
    ParsedRow,
    _file_error,
    contains_nul,
    decode_upload,
)
from soccer.models import (
    Match,
    MatchReferee,
    Referee,
    RefereeLeagueEligibility,
    RefereeTeamConflict,
)
from soccer.referees.assignments import scheduled_assignments_against
from soccer.schedule.timing import effective_match_duration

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

_WINDOW_FORMAT = (
    'Expected "YYYY-MM-DD HH:MM-HH:MM" or "YYYY-MM-DD HH:MM - YYYY-MM-DD HH:MM", separated by ";"'
)
_DATE = r"(\d{4}-\d{2}-\d{2})"
_TIME = r"(\d{1,2}:\d{2})"
_SAME_DAY_WINDOW = re.compile(rf"{_DATE}\s+{_TIME}\s*-\s*{_TIME}")
_SPAN_WINDOW = re.compile(rf"{_DATE}\s+{_TIME}\s*-\s*{_DATE}\s+{_TIME}")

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


def normalize_name(s: str) -> str:
    """Case-, whitespace- and Unicode-form-insensitive key (see ``core.affiliation.name_key``)."""
    return name_key(s)


def full_name(data: dict) -> str:
    return f"{data['first_name']} {data['last_name']}".strip()


def windows_from_iso(pairs) -> list[tuple[datetime.datetime, datetime.datetime]]:
    """``ParsedRow.data["windows"]`` (``[start_iso, end_iso]`` pairs) as aware datetimes."""
    return [
        (datetime.datetime.fromisoformat(s), datetime.datetime.fromisoformat(e)) for s, e in pairs
    ]


def windows_to_iso(windows) -> list[list[str]]:
    """The JSON-safe inverse of ``windows_from_iso``."""
    return [[start.isoformat(), end.isoformat()] for start, end in windows]


class _NonexistentTime(ValueError):
    """A wall-clock time the zone skips (the spring-forward gap)."""


def _moment(date_text: str, time_text: str, tz: zoneinfo.ZoneInfo) -> datetime.datetime:
    hour, minute = time_text.split(":")
    wall = datetime.datetime.combine(
        datetime.date.fromisoformat(date_text), datetime.time(int(hour), int(minute))
    )
    aware = wall.replace(tzinfo=tz)
    # A skipped time does not survive the trip through UTC: it comes back an hour later.
    # An ambiguous one (clocks go back) does survive and reads as its first occurrence.
    if aware.astimezone(datetime.UTC).astimezone(tz).replace(tzinfo=None) != wall:
        raise _NonexistentTime(
            f'"{date_text} {wall:%H:%M}" doesn\'t exist in {tz.key} (clocks change)'
        )
    return aware


def parse_windows(
    text: str, tz: zoneinfo.ZoneInfo
) -> list[tuple[datetime.datetime, datetime.datetime]]:
    """``;``-separated availability windows as aware ``(start, end)`` pairs; ``ValueError`` if bad."""
    windows = []
    for item in text.split(";"):
        item = item.strip()
        if not item:
            continue
        try:
            if m := _SAME_DAY_WINDOW.fullmatch(item):
                day, start_time, end_time = m.groups()
                start, end = _moment(day, start_time, tz), _moment(day, end_time, tz)
            elif m := _SPAN_WINDOW.fullmatch(item):
                start_day, start_time, end_day, end_time = m.groups()
                start, end = _moment(start_day, start_time, tz), _moment(end_day, end_time, tz)
            else:
                raise ValueError(item)
        except _NonexistentTime as exc:
            raise ValueError(f'Window "{item}": {exc}.') from None
        except ValueError:
            if hint := _midnight_hint(item):
                raise ValueError(
                    f'Window "{item}" uses 24:00. Write midnight as 00:00 of the next day: '
                    f'"{hint}".'
                ) from None
            raise ValueError(f'Cannot read window "{item}". {_WINDOW_FORMAT}.') from None
        # Aware datetimes sharing one tzinfo compare by wall clock; compare real instants.
        start_utc, end_utc = start.astimezone(datetime.UTC), end.astimezone(datetime.UTC)
        if end_utc < start_utc:
            raise ValueError(f'Window "{item}" ends before it starts.')
        if end_utc == start_utc:
            raise ValueError(f'Window "{item}" starts and ends at the same time.')
        windows.append((start, end))
    return windows


def _midnight_hint(item: str) -> str | None:
    """``item`` with each 24:00 written as 00:00 of the next day; None if it has no 24:00."""
    if m := _SAME_DAY_WINDOW.fullmatch(item):
        day, start_time, end_time = m.groups()
        start_day = end_day = day
    elif m := _SPAN_WINDOW.fullmatch(item):
        start_day, start_time, end_day, end_time = m.groups()
    else:
        return None
    if "24:00" not in (start_time, end_time):
        return None
    try:
        start_day = datetime.date.fromisoformat(start_day)
        end_day = datetime.date.fromisoformat(end_day)
    except ValueError:  # not a real date: the generic message fits better
        return None
    next_day = datetime.timedelta(days=1)
    if m.re is _SAME_DAY_WINDOW and start_time == "24:00":
        end_day += next_day  # "24:00-02:00" is the small hours of the next day
    if start_time == "24:00":
        start_day, start_time = start_day + next_day, "00:00"
    if end_time == "24:00":
        end_day, end_time = end_day + next_day, "00:00"
    return f"{start_day} {start_time} - {end_day} {end_time}"


def window_warning(name: str, windows, tz) -> str | None:
    """Windows that overlap or meet stay separate rows, and auto-place needs one window to
    hold a whole match; say so and suggest the one window they add up to."""
    spans = sorted(
        (start.astimezone(datetime.UTC), end.astimezone(datetime.UTC)) for start, end in windows
    )
    groups: list[list[tuple]] = []
    for span in spans:
        if groups and span[0] <= max(end for _, end in groups[-1]):
            groups[-1].append(span)
        else:
            groups.append([span])
    clashes = [group for group in groups if len(group) > 1]
    if not clashes:
        return None
    parts = []
    for group in clashes:
        overlap = any(
            later[0] < max(end for _, end in group[:i]) for i, later in enumerate(group) if i
        )
        shown = " and ".join(format_window(start, end, tz) for start, end in group)
        merged = format_window(group[0][0], max(end for _, end in group), tz)
        parts.append(
            f'{shown} {"overlap" if overlap else "meet"}; write "{merged}" '
            "if that is one stretch of time"
        )
    return (
        f"{name}: {'. '.join(parts)}. They are kept as separate windows, and automatic scheduling "
        "only assigns a match that fits inside one window."
    )


def parse_referee_file(file_like: IO[bytes], filename: str, tournament) -> ParsedImport:
    """``.json`` is an array of objects keyed like the CSV header; anything else is CSV."""
    is_json = filename.lower().endswith(".json")
    text = decode_upload(file_like, nul_error=JSON_NUL_ERROR if is_json else NUL_ERROR)
    if isinstance(text, ParsedImport):
        return text

    try:
        tz = zoneinfo.ZoneInfo(tournament.timezone)
    except zoneinfo.ZoneInfoNotFoundError, ValueError:
        return _file_error(f"Tournament timezone {tournament.timezone!r} is not a valid IANA zone.")

    loaded = _load_json(text) if is_json else _load_csv(text)
    if isinstance(loaded, ParsedImport):
        return loaded
    header, records = loaded
    if "region" in header and "regions" not in header:
        # The old single-region column: read as the list column.
        header = ["regions" if h == "region" else h for h in header]
        for _, raw in records:
            if "region" in raw:
                raw["regions"] = raw.pop("region")

    file_errors = []
    dupes = sorted(name for name, count in Counter(header).items() if count > 1)
    if dupes:
        file_errors.append(f"Duplicate column(s): {', '.join(dupes)}")
    missing = [c for c in REQUIRED_COLUMNS if c not in header]
    extra = sorted({h or "(blank)" for h in header} - set(COLUMNS) - set(LEGACY_COLUMNS))
    if missing:
        file_errors.append(f"Missing columns: {', '.join(missing)}")
    if extra:
        file_errors.append(f"Unexpected columns: {', '.join(extra)}")
    if file_errors:
        return _file_error(*file_errors)

    if not records:
        return _file_error("The file has no referee rows.")
    if len(records) > MAX_ROWS:
        return _file_error(f"Too many rows ({len(records)}). Max {MAX_ROWS} per import.")

    rows = _validate_and_classify(records, set(header), tournament, tz)
    counts = Counter(row.action for row in rows)
    summary = {action: counts[action] for action in ACTIONS}
    warnings = [LEGACY_POSITION_WARNING] if "position" in header else []
    return ParsedImport(
        rows=rows,
        file_errors=[],
        summary=summary,
        columns=frozenset(header) - set(LEGACY_COLUMNS),
        file_warnings=warnings,
    )


def _load_json(text: str):
    """``(header, [(row_number, raw)])`` or a file-level ``ParsedImport`` error."""
    try:
        items = json.loads(text)
    except json.JSONDecodeError as exc:
        return _file_error(f"File is not valid JSON: {exc}")
    except RecursionError:
        return _file_error("File is not valid JSON: it is nested too deeply.")
    if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
        return _file_error("JSON file must be an array of objects.")
    # A cell is a scalar or a flat list, as in the CSV. Deeper nesting json.loads still
    # accepts would overflow the recursion in ``_text``.
    if any(not _is_cell(value) for item in items for value in item.values()):
        return _file_error(
            "JSON values must be text, numbers, true/false, null or a list of those."
        )
    # A "\u0000" escape decodes to the NUL the raw-text check already refuses.
    if contains_nul(items):
        return _file_error(JSON_NUL_ERROR)
    header = list(dict.fromkeys(key for item in items for key in item))
    return header, list(enumerate(items, start=2))


def _is_scalar(value) -> bool:
    return value is None or isinstance(value, str | int | float | bool)


def _is_cell(value) -> bool:
    if isinstance(value, list):
        return all(_is_scalar(v) for v in value)
    return _is_scalar(value)


def _load_csv(text: str):
    try:
        raw_rows = list(csv.reader(io.StringIO(text)))
    except csv.Error as exc:
        return _file_error(f"File is not valid CSV: {exc}")
    header = [h.strip() for h in raw_rows[0]] if raw_rows else []
    # Excel exports Europe's CSV with ``;``; the whole header then lands in one cell.
    if len(header) == 1 and ";" in header[0]:
        return _file_error("File looks semicolon-separated; save it as comma-separated CSV.")
    records = []
    # Row numbers count the header as row 1 and blank rows, as a spreadsheet does.
    for row_number, cells in enumerate(raw_rows[1:], start=2):
        if not any(cell.strip() for cell in cells):
            continue
        raw = dict(zip(header, cells, strict=False))
        raw[_EXTRA_CELLS_KEY] = cells[len(header) :]
        records.append((row_number, raw))
    return header, records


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
        self.leagues = dict(
            League.objects.filter(tournament=tournament).values_list("abbrev", "pk")
        )
        self.league_codes = sorted(self.leagues)
        self.by_code = {code.casefold(): pk for code, pk in self.leagues.items()}
        self.abbrev_by_id = {pk: code for code, pk in self.leagues.items()}
        self.team_label: dict[int, str] = {}
        self.teams_by_name: dict[str, list[tuple[int, str]]] = defaultdict(list)
        for pk, name, abbrev in Team.objects.filter(league__tournament=tournament).values_list(
            "pk", "name", "league__abbrev"
        ):
            self.team_label[pk] = f"{name} ({abbrev})"
            self.teams_by_name[normalize_name(name)].append((pk, abbrev))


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
        valid = ", ".join(lookups.league_codes) or "no leagues yet"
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
        return normalize_name(name) in lookups.teams_by_name

    if is_team(text):
        return [text]
    names = []
    for piece in _split(text, ";"):
        names.extend([piece] if is_team(piece) else _split(piece, ","))
    return names


def _parse_teams(text: str, lookups: _Lookups, errors: dict, data: dict) -> None:
    ids, problems = [], []
    for name in _team_names(text, lookups):
        matches = lookups.teams_by_name.get(normalize_name(name), [])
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


def _parse_windows_cell(text: str, tournament, tz, errors: dict, data: dict) -> None:
    try:
        windows = parse_windows(text, tz)
        for start, end in windows:
            try:
                check_window_in_tournament(tournament, start, end)
            except ValidationError as exc:
                raise ValueError(f"{format_window(start, end, tz)}: {exc.messages[0]}") from None
    except ValueError as exc:
        errors["available_windows"] = str(exc)
        return
    pairs = dict.fromkeys((start.isoformat(), end.isoformat()) for start, end in windows)
    data["windows"] = [list(pair) for pair in pairs]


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


def _parse_row(raw: dict, row_number: int, present: set, lookups: _Lookups, tournament, tz):
    """Shape checks shared by create and update rows. Absent columns set no ``data`` key."""
    errors: dict[str, str] = {}

    def cell(key: str) -> str:
        return _text(raw.get(key))

    if any(_text(extra) for extra in raw.get(_EXTRA_CELLS_KEY) or []):
        errors["__all__"] = "Row has extra cells beyond the header columns."

    data: dict = {}
    for key in REQUIRED_COLUMNS:
        # NFC: a decomposed "ü" is stored like the composed one keyboards type.
        value = " ".join(unicodedata.normalize("NFC", cell(key)).split())
        data[key] = value
        if not value:
            errors[key] = "Required."
        elif len(value) > _NAME_MAX_LENGTH:
            errors[key] = f"Too long (max {_NAME_MAX_LENGTH} characters)."

    if "active" in present:
        active = cell("active").casefold()
        if not active or active in _TRUE:
            data["active"] = True
        elif active in _FALSE:
            data["active"] = False
        else:
            errors["active"] = f"Not a yes/no value: {cell('active')!r}"

    if "experience" in present:
        _parse_experience(cell("experience"), errors, data)

    if "past_events" in present:
        past_events = cell("past_events")
        if not past_events:
            data["past_events"] = None
        else:
            try:
                value = int(past_events)
                if not 0 <= value <= _PAST_EVENTS_MAX:
                    raise ValueError
            except ValueError:
                errors["past_events"] = f"Not a whole number of past tournaments: {past_events!r}"
            else:
                data["past_events"] = value

    if "organizations" in present:
        organizations = split_organizations(cell("organizations"))
        try:
            validate_organizations(organizations)
        except ValidationError as exc:
            errors["organizations"] = exc.messages[0]
        else:
            data["organizations"] = organizations

    if "regions" in present:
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

    if "eligible_leagues" in present:
        _parse_leagues(cell("eligible_leagues"), lookups, errors, data)
    warnings: dict[str, str] = {}
    if "available_windows" in present:
        _parse_windows_cell(cell("available_windows"), tournament, tz, errors, data)
        windows = windows_from_iso(data.get("windows", []))
        if warning := window_warning(full_name(data), windows, tz):
            warnings["available_windows"] = warning
    if "cannot_host" in present:
        _parse_teams(cell("cannot_host"), lookups, errors, data)
    if "login_email" in present:
        email = cell("login_email").strip().lower()
        try:
            if email:
                validate_email(email)
        except ValidationError:
            errors["login_email"] = f"Not an email address: {cell('login_email')!r}"
        else:
            data["login_email"] = email
    if "notify_consent" in present:
        consent = cell("notify_consent").casefold()
        if not consent or consent in _FALSE:
            data["notify_consent"] = False
        elif consent in _TRUE:
            data["notify_consent"] = True
        else:
            errors["notify_consent"] = f"Not a yes/no value: {cell('notify_consent')!r}"

    return ParsedRow(
        row_number=row_number,
        action="error" if errors else "create",
        data=data,
        errors=errors,
        warnings=warnings,
    )


def _name_key(data: dict) -> str:
    return normalize_name(full_name(data))


def _validate_and_classify(records, present: set, tournament, tz) -> list[ParsedRow]:
    """Order matters: classify, flag duplicates, then fill in defaults / carried values."""
    lookups = _Lookups(tournament)
    rows = [
        _parse_row(raw, row_number, present, lookups, tournament, tz) for row_number, raw in records
    ]

    named = [r for r in rows if not ({"first_name", "last_name"} & r.errors.keys())]
    existing_by_name: dict[str, list[Referee]] = defaultdict(list)
    if named:
        for referee in Referee.objects.filter(tournament=tournament).select_related("person__user"):
            existing_by_name[normalize_name(referee.person.full_name)].append(referee)
    existing: dict[int, Referee] = {}
    for row in named:
        matches = existing_by_name.get(_name_key(row.data), [])
        if len(matches) > 1:
            row.errors["name"] = (
                f"{len(matches)} referees in this tournament are already named "
                f"{full_name(row.data)}; rename or delete the extras first."
            )
            row.action = "error"
        elif matches:
            row.existing_pk = matches[0].pk
            existing[matches[0].pk] = matches[0]
            if row.action == "create":
                row.action = "update"

    _flag_duplicate_names(named)

    _check_login_emails(rows, existing, tournament)
    updates = [r for r in rows if r.action == "update"]
    state = _ExistingState([r.existing_pk for r in updates], tz)
    for row in rows:
        if row.action == "create":
            for key, default in _DEFAULTS.items():
                row.data.setdefault(key, list(default) if isinstance(default, list) else default)
            _check_notify_consent(row, tournament)
            if "available_windows" in present:
                _warn_replaced_windows(row, tournament, tz)
        elif row.action == "update":
            _fill_from_existing(row, existing[row.existing_pk], state, lookups, tz)
            if not row.diff:
                row.action = "unchanged"

    updates = [r for r in updates if r.action == "update"]
    assignments = _scheduled_assignments([r.existing_pk for r in updates])
    for row in updates:
        referee = existing[row.existing_pk]
        problems = _problems(
            referee, assignments.get(referee.pk, []), row.data, state.current(referee)
        )
        if problems:
            row.errors["assignments"] = "; ".join(problems)
            row.action = "error"
            continue
        if matches := conflict_unassignments(referee, row.data, state.current(referee)):
            row.data["unassign_match_ids"] = [match.pk for match in matches]
            # Listed again in the preview's confirm box, which the import needs ticked.
            row.data["unassign_matches"] = _unassign_lines(matches, row.data)
            row.warnings["unassign"] = _unassign_text(row.data["unassign_matches"])
    return rows


def _warn_replaced_windows(row: ParsedRow, tournament, tz) -> None:
    """A create row that joins a person already here (by e-mail or sign-in account, else name) replaces the windows
    that person gave on their application: say so. No assignment check is needed: a person
    without a referee add-on has no matches (the same check, ``availability_problems``, guards
    every other way hours change)."""
    from django.contrib.auth import get_user_model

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


def _unassign_lines(matches, data) -> list[dict]:
    """``[{"match": code, "teams": "A and B"}]``: each match and its teams the row adds as
    a conflict (JSON-safe, for the stash)."""
    added = set(data["conflict_team_ids"])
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


def _flag_duplicate_names(rows: list[ParsedRow]) -> None:
    groups: dict[str, list[ParsedRow]] = defaultdict(list)
    for row in rows:
        if row.action != "error":
            groups[_name_key(row.data)].append(row)
    for dup_rows in groups.values():
        if len(dup_rows) < 2:
            continue
        for row in dup_rows:
            others = ", ".join(str(r.row_number) for r in dup_rows if r is not row)
            row.action = "error"
            row.errors["name"] = f"Duplicate of row(s) {others} in this file."


class _ExistingState:
    """What the referees being updated hold today, loaded in three batched queries."""

    def __init__(self, referee_pks: list[int], tz):
        self.league_ids: dict[int, list[int]] = defaultdict(list)
        self.windows: dict[int, list[tuple]] = defaultdict(list)
        self.team_ids: dict[int, list[int]] = defaultdict(list)
        if not referee_pks:
            return
        for referee_id, league_id in RefereeLeagueEligibility.objects.filter(
            referee_id__in=referee_pks
        ).values_list("referee_id", "league_id"):
            self.league_ids[referee_id].append(league_id)
        for referee_id, starts_at, ends_at in PersonAvailability.objects.filter(
            person__referee__in=referee_pks
        ).values_list("person__referee", "starts_at", "ends_at"):
            self.windows[referee_id].append((starts_at.astimezone(tz), ends_at.astimezone(tz)))
        for referee_id, team_id in RefereeTeamConflict.objects.filter(
            referee_id__in=referee_pks
        ).values_list("referee_id", "team_id"):
            self.team_ids[referee_id].append(team_id)

    def current(self, referee: Referee) -> dict:
        """The referee as stored today, in the shape of ``ParsedRow.data``."""
        return {
            "active": referee.active,
            "league_ids": list(self.league_ids[referee.pk]),
            "windows": windows_to_iso(self.windows[referee.pk]),
            "conflict_team_ids": list(self.team_ids[referee.pk]),
        }


def _fill_from_existing(row: ParsedRow, referee: Referee, state, lookups: _Lookups, tz) -> None:
    """Carry over values for columns the file lacks; diff the ones it replaces."""
    pk = referee.pk
    data = row.data
    data.setdefault("active", referee.active)
    data.setdefault("experience", _level_text(referee.experience_level))
    data.setdefault("past_events", referee.past_events)
    data.setdefault("organizations", list(referee.organizations))
    data.setdefault("regions", list(referee.regions))
    current_email = referee_email(referee)
    data.setdefault("login_email", current_email)
    if data["login_email"] != current_email:
        row.diff["login_email"] = f"{current_email or 'none'} → {data['login_email'] or 'none'}"

    person = referee.person
    old_name = person.full_name.strip()
    if (data["first_name"], data["last_name"]) != (person.first_name, person.last_name):
        if full_name(data) == old_name:  # a word moved between first and last name
            old_name = f"{person.first_name} / {person.last_name}"
            row.diff["name"] = f"{old_name} → {data['first_name']} / {data['last_name']}"
        else:
            row.diff["name"] = f"{old_name} → {full_name(data)}"
    if data["active"] != referee.active:
        row.diff["active"] = f"{_yes_no(referee.active)} → {_yes_no(data['active'])}"
    if data["experience"] != _level_text(referee.experience_level):
        row.diff["experience"] = (
            f"{_or_none(_level_text(referee.experience_level))} → {_or_none(data['experience'])}"
        )
    if data["past_events"] != referee.past_events:
        row.diff["past_events"] = (
            f"{_or_none(referee.past_events)} → {_or_none(data['past_events'])}"
        )

    if data["organizations"] != list(referee.organizations):
        row.diff["organizations"] = (
            f"{_list_text(referee.organizations)} → {_list_text(data['organizations'])}"
        )
    if data["regions"] != list(referee.regions):
        row.diff["regions"] = (
            f"{_list_text(map(region_name, referee.regions))} → "
            f"{_list_text(map(region_name, data['regions']))}"
        )

    old_league_ids = state.league_ids[pk]
    data.setdefault("league_ids", sorted(old_league_ids))
    old_windows = sorted(state.windows[pk])
    data.setdefault("windows", windows_to_iso(old_windows))
    old_team_ids = state.team_ids[pk]
    data.setdefault("conflict_team_ids", sorted(old_team_ids))

    new_windows = sorted(windows_from_iso(data["windows"]))
    changes = {
        "eligible_leagues": (
            {lookups.abbrev_by_id[i] for i in old_league_ids},
            {lookups.abbrev_by_id[i] for i in data["league_ids"]},
        ),
        # Lists, not sets: a window stored twice by hand must still count as a change.
        "available_windows": (
            old_windows,
            new_windows,
        ),
        "cannot_host": (
            {lookups.team_label.get(i, f"team #{i}") for i in old_team_ids},
            {lookups.team_label.get(i, f"team #{i}") for i in data["conflict_team_ids"]},
        ),
    }
    for key, (before, after) in changes.items():
        if before != after:
            row.diff[key] = f"{_show(before, tz)} → {_show(after, tz)}"
    _check_notify_consent(row, lookups.tournament)


def _check_login_emails(rows, existing: dict, tournament) -> None:
    """A login email must be unique in the file and in the tournament (the form's rules,
    ``core.people.service.referee_email_holder``)."""
    from django.contrib.auth import get_user_model

    given = [r for r in rows if r.action != "error" and r.data.get("login_email")]
    if not given:
        return
    in_file: dict[str, list[ParsedRow]] = defaultdict(list)
    for row in given:
        in_file[row.data["login_email"]].append(row)
    accounts = {
        user.email.lower(): user
        for user in get_user_model().objects.filter(email__in=list(in_file))
    }
    for email, group in in_file.items():
        for row in group:
            others = [r for r in group if r is not row]
            if others:
                names = ", ".join(str(r.row_number) for r in others)
                row.errors["login_email"] = (
                    f"Also the sign-in email of row(s) {names} in this file."
                )
            else:
                own = existing.get(row.existing_pk)
                kind, _other = referee_email_holder(
                    tournament,
                    email,
                    accounts.get(email),
                    person_id=own.person_id if own else None,
                    new=own is None,
                )
                if kind in HOLDER_ERRORS:
                    row.errors["login_email"] = HOLDER_ERRORS[kind]
            if "login_email" in row.errors:
                row.action = "error"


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
    from core.notifications.optin import has_active_optin, has_opted_out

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


def _yes_no(value: bool) -> str:
    return "yes" if value else "no"


def _or_none(value) -> str:
    return "(none)" if value is None else str(value)


def _show(items: set, tz) -> str:
    """Leagues / teams are strings, windows are ``(start, end)`` pairs."""
    shown = sorted(format_window(*item, tz) if isinstance(item, tuple) else item for item in items)
    return ", ".join(shown) or "(none)"


def _scheduled_assignments(referee_pks: list[int]) -> dict[int, list[MatchReferee]]:
    """Scheduled matches only: completed / forfeited ones are history."""
    grouped: dict[int, list[MatchReferee]] = defaultdict(list)
    if not referee_pks:
        return grouped
    queryset = MatchReferee.objects.filter(
        referee_id__in=referee_pks, match__status=Match.Status.SCHEDULED
    ).select_related(
        "match__stage__league__tournament__schedule_template",
        "match__home_team",
        "match__away_team",
    )
    for assignment in queryset:
        grouped[assignment.referee_id].append(assignment)
    return grouped


def current_data(referee: Referee) -> dict:
    """The referee as stored now (read from the database), in the shape of ``ParsedRow.data``."""
    return {
        "active": referee.active,
        "experience": _level_text(referee.experience_level),
        "past_events": referee.past_events,
        "organizations": list(referee.organizations),
        "regions": list(referee.regions),
        "league_ids": list(referee.league_eligibilities.values_list("league_id", flat=True)),
        "windows": windows_to_iso(referee.person.availability.values_list("starts_at", "ends_at")),
        "conflict_team_ids": list(referee.conflicts.values_list("team_id", flat=True)),
    }


def assignment_problems(referee: Referee, data: dict, current: dict | None = None) -> list[str]:
    """How ``data`` would break the referee's scheduled match assignments (same rules as
    ``MatchReferee._first_problem``); empty when the overwrite is safe.

    Only problems the overwrite introduces count: the Assign button and the catigoal
    import skip these checks, so an assignment may already break them today.
    """
    if current is None:
        current = current_data(referee)
    assignments = _scheduled_assignments([referee.pk]).get(referee.pk, [])
    return _problems(referee, assignments, data, current)


def broken_assignments(referee: Referee, data: dict, current: dict) -> list[MatchReferee]:
    """The scheduled assignments behind :func:`assignment_problems`: those ``data`` breaks
    and ``current`` does not."""
    assignments = _scheduled_assignments([referee.pk]).get(referee.pk, [])
    return [a for a in assignments if _problems(referee, [a], data, current)]


def _problems(
    referee: Referee, assignments: list[MatchReferee], data: dict, current: dict
) -> list[str]:
    """Problems under ``data`` minus those that already hold under ``current``."""
    existing = set(_all_problems(referee, assignments, current))
    return [p for p in _all_problems(referee, assignments, data) if p not in existing]


def _all_problems(referee: Referee, assignments: list[MatchReferee], data: dict) -> list[str]:
    name = referee.person.full_name
    windows = windows_from_iso(data["windows"])
    league_ids = set(data["league_ids"])
    problems = []
    for assignment in assignments:
        match = assignment.match
        prefix = f"{name} is assigned to {match.code} but would no longer be"
        if not data["active"]:
            problems.append(f"{prefix} active")
        start = match.scheduled_start
        if start is not None:
            end = start + effective_match_duration(match)
            if not any(w_start <= start and w_end >= end for w_start, w_end in windows):
                tz = zoneinfo.ZoneInfo(match.stage.league.tournament.timezone)
                # Volunteers read this one too, when they send their form again.
                text = gettext(
                    "%(name)s is assigned to %(match)s but would no longer be available %(time)s"
                )
                when = fmt_when(start, tz)
                problems.append(text % {"name": name, "match": match.code, "time": when})
        league = match.stage.league
        if league.pk not in league_ids:
            problems.append(f"{prefix} eligible for {league.abbrev}")
    return problems


def conflict_unassignments(referee: Referee, data: dict, current: dict) -> list[Match]:
    """Upcoming matches the new conflicts in ``data`` take the referee off (soccer.referees.assignments
    rule: a conflict with a team of a still-scheduled match unassigns, after a confirmation)."""
    added = set(data["conflict_team_ids"]) - set(current["conflict_team_ids"])
    return scheduled_assignments_against(referee, added)
