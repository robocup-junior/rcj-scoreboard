"""What each pop-up of the rule graph editor asks for, and reading the answers back.

One descriptor list per node type (``fields_for``) drives both the form and ``read_settings``, so
what the form shows is exactly what is validated. ``binds`` is never a field. Unknown settings keys
survive an edit, and stored settings of the wrong kind never raise. Values are typed by field kind:
``text``, ``int`` (whole number), ``decimal`` (a number of up to 6 decimals typed as ``1.4``, stored
as normalised text), ``tick`` (bool), ``select`` and ``rows`` (a list of dicts keyed by the columns;
a column may itself be ``rows``, and may show only for some value of an earlier column of its row).
"""

import re
from dataclasses import dataclass

from core.rule_graph.units import INT_MAX, MAX_ROWS, decimal_text, parse_decimal, whole
from core.web.widgets import PickGroup

_WHOLE = re.compile(r"-?\d+")


@dataclass(frozen=True)
class Field:
    key: str
    label: str
    kind: str  # text | int | decimal | tick | select | rows
    choices: tuple = ()  # (value, label) pairs for select
    help: str = ""
    shows: dict | None = None  # rows column only: {earlier column key: [values]}
    columns: tuple = ()  # rows: the Fields of one row
    nullable: bool = False  # int, select: empty means "none"
    min_rows: int = 0  # rows: at least this many


def _int(key, label, **kw):
    return Field(key, label, "int", **kw)


def _select(key, label, choices, **kw):
    return Field(key, label, "select", choices=tuple(choices), **kw)


KIND_CHOICES = [
    ("tick", "Tick (yes / no)"),
    ("count", "Count"),
    ("capped", "Capped count"),
    ("number", "Number"),
    ("choice", "Choice (one of several)"),
]
OPS = [
    ("gt", "a is more than b"),
    ("gte", "a is at least b"),
    ("lt", "a is less than b"),
    ("lte", "a is at most b"),
    ("eq", "a equals b"),
]
_OPTIONS = Field(
    "options",
    "Options",
    "rows",
    shows={"kind": ["choice"]},
    columns=(Field("key", "Key", "text"), Field("label", "Name", "text")),
)


NORMALIZE_MODES = [
    ("none", "Keep the value"),
    ("max", "To the maximum"),
    ("best", "To the best team"),
]
WEIGHT_MODES = [
    ("percent", "Percent (weights of 100 in all)"),
    ("points", "Points (plain factors)"),
]
ROUND_MODES = [("up", "up (toward the higher number)"), ("even", "to the even number")]
COMBINES = [("average", "Average of the stages"), ("sum", "Sum of the stages")]


PART_FIELDS = {
    "assessed": (
        "Document or interview",
        "Its questions, maximum and name follow the one you pick.",
    ),
    "competition": ("Competition", "A run stage, the Technical Challenge or the gameplay place."),
}


def flat_choices(choices) -> list[str]:
    """The values of a grouped choice list: ``(value, label)`` pairs and ``(PickGroup, [pairs])`` groups."""
    values = []
    for value, label in choices:
        if isinstance(value, PickGroup):
            values.extend(flat_choices(label))
        else:
            values.append(value)
    return values


def _part_field(label, help, choices) -> Field:
    """The pick of a document, interview or competition; plain text where no choices are given."""
    if choices is None or "part" not in choices:
        return Field("part", label, "text", help=help)
    return _select("part", label, choices["part"], help=help, nullable=True)


def _scoring_fields(t: str, choices=None) -> list[Field] | None:
    """The pop-up fields of the scoring-graph node types, or ``None`` for any other type."""
    if t == "trim":
        return [
            _int("drop", "Drop this many highest and lowest"),
            _int(
                "from", "Only from this many judges", help="With fewer judges: the plain average."
            ),
        ]
    if t == "normalize":
        return [
            _select("mode", "Scale", NORMALIZE_MODES),
            Field("maximum", "Maximum", "decimal", help="Used when no maximum is wired in."),
            Field("to", "Scale to", "decimal"),
        ]
    if t == "places":
        return [
            Field(
                "top",
                "Points of the first places",
                "text",
                help="Comma separated, like 30, 27, 25.",
            ),
            Field(
                "base",
                "Base",
                "decimal",
                help="Later places get the base minus the place, at least 0.",
            ),
        ]
    if t == "weighted":
        return [
            _select("mode", "Weights are", WEIGHT_MODES),
            Field(
                "entries",
                "Entries",
                "rows",
                help="Each entry becomes an input; the weight multiplies its value.",
                columns=(
                    Field("key", "Key", "text"),
                    Field("label", "Name", "text"),
                    Field("weight", "Weight", "decimal"),
                ),
            ),
        ]
    if t == "round":
        return [
            _int("decimals", "Decimals (0 to 6)"),
            _select("mode", "A half goes", ROUND_MODES),
        ]
    if t in PART_FIELDS:
        label, help = PART_FIELDS[t]
        return [_part_field(label, help, choices)]
    if t == "hand":
        return [Field("key", "Key", "text"), Field("max", "Maximum", "decimal")]
    if t == "allstages":
        return [_select("combine", "Combine", COMBINES)]
    return None


SEAT_ROLE_CHOICES = [
    ("any", "Any seat"),
    ("chair", "Chair"),
    ("league_rep", "League representative"),
    ("member", "Member"),
]
SEAT_BRANCH_CHOICES = [
    ("election", "The branch of the election"),
    ("any", "Junior or Major"),
    ("junior", "Junior"),
    ("major", "Major"),
]
LEAGUE_CHOICES = [("election", "The league of the election"), ("any", "Any league")]
POSITION_CHOICES = [
    ("trustee", "RCF trustee"),
    ("executive", "RoboCupJunior executive"),
    ("committee", "Committee member"),
]
VOTE_CHOICES = [
    ("one", "One vote each"),
    ("team", "One vote for each confirmed team, cast by its mentor"),
]
_LEAGUE_HELP = "“election”, “any”, or the key of one league."


def _league_field(choices) -> Field:
    """Which league a box means; a pick list where the page hands in the region's leagues."""
    if choices is None or "league" not in choices:
        return Field("league", "League", "text", help=_LEAGUE_HELP)
    return _select("league", "League", [*LEAGUE_CHOICES, *choices["league"]])


def _election_fields(t: str, choices=None) -> list[Field] | None:
    """The pop-up fields of the boxes of an election rule, or ``None`` for any other type."""
    if t in ("seat_now", "seat_terms", "seat_years"):
        seat = [
            _select("role", "Seat", SEAT_ROLE_CHOICES),
            _select("branch", "Branch", SEAT_BRANCH_CHOICES),
            _league_field(choices),
        ]
        if t == "seat_terms":
            seat.append(
                _int(
                    "break_years",
                    "A break shorter than this many years does not start the count again",
                )
            )
        return seat
    if t == "team_mentor":
        return [_league_field(choices)]
    if t == "slot_position":
        return [_select("position", "Position", POSITION_CHOICES)]
    if t == "has_vote":
        return [_select("votes", "Votes", VOTE_CHOICES)]
    return None


def _fields(node: dict, choices=None) -> list[Field]:
    t = node.get("type")
    if (scoring := _scoring_fields(t, choices)) is not None:
        return scoring
    if (election := _election_fields(t, choices)) is not None:
        return election
    if t == "count":
        return [
            _int("min", "Lowest", nullable=True, help="Leave empty for no lowest."),
            _int("max", "Highest", nullable=True, help="Leave empty for no highest."),
        ]
    if t == "capped":
        return [_int("max", "Highest (at least 1)")]
    if t == "time":
        return [_int("limit", "Time limit (seconds)", nullable=True)]
    if t == "list":
        return [
            Field(
                "fields",
                "Fields",
                "rows",
                help="Each field becomes a column of the rows; a choice gets one yes / no per option.",
                columns=(
                    Field("key", "Key", "text"),
                    Field("label", "Name", "text"),
                    _select("kind", "Kind", KIND_CHOICES),
                    _int("min", "Lowest", nullable=True),
                    _int("max", "Highest", nullable=True),
                    _OPTIONS,
                ),
            )
        ]
    if t == "number":
        return [Field("value", "Number", "decimal", help="Up to 6 decimals, like 1.4.")]
    if t == "compare":
        return [_select("op", "Yes when", OPS)]
    if t == "lookup":
        return [
            Field(
                "values",
                "Numbers",
                "rows",
                help="One row per index; the first row is index 0. An index below or above takes the first or last.",
                columns=(Field("value", "Number", "decimal"),),
                min_rows=1,
            )
        ]
    return []  # every other node: only the name


def fields_for(node: dict, choices=None) -> list[Field]:
    """The pop-up's fields; ``choices`` (``{"part": grouped choices}``) turns the part field of
    ``assessed`` and ``competition`` into a pick list."""
    return [Field("label", "Name", "text"), *_fields(node, choices)]


def link_fields(link: dict) -> list[Field]:
    return [Field("label", "Name", "text")]


# --- stored settings <-> field values -------------------------------------------------------


def _text(value) -> str:
    return value if isinstance(value, str) else ""


def _number_text(value) -> str:
    """A stored number as the text a person would type; garbage shows as empty."""
    if isinstance(value, bool) or not isinstance(value, int | str):
        return ""
    return str(value)


def _field_row(f: dict) -> dict:
    """One stored List field as the values of its row."""
    options = f.get("options")
    return {
        "key": _text(f.get("key")),
        "label": _text(f.get("label")),
        "kind": _text(f.get("kind")),
        "min": whole(f.get("min")),
        "max": whole(f.get("max")),
        "options": [
            {"key": _text(o.get("key")), "label": _text(o.get("label"))}
            for o in (options if isinstance(options, list) else [])
            if isinstance(o, dict)
        ],
    }


def _load(settings: dict, key: str):
    value = settings.get(key)
    if key == "fields":
        return (
            [_field_row(f) for f in value if isinstance(f, dict)] if isinstance(value, list) else []
        )
    if key == "values":
        return [{"value": _number_text(v)} for v in value] if isinstance(value, list) else []
    if key == "value":
        return _number_text(value)
    if key in ("entries", "questions"):
        number = "weight" if key == "entries" else "top"
        return [
            {
                "key": _text(e.get("key")),
                "label": _text(e.get("label")),
                number: _number_text(e.get(number)),
            }
            for e in (value if isinstance(value, list) else [])
            if isinstance(e, dict)
        ]
    return value


def current_values(node: dict) -> dict:
    """The form's starting values, one per field key."""
    settings = node.get("settings") if isinstance(node.get("settings"), dict) else {}
    out = {"label": node.get("label", "")}
    if node.get("type") == "round":  # stored without settings before they existed
        settings = {"decimals": 0, "mode": "up", **settings}
    for f in _fields(node):
        out[f.key] = _load(settings, f.key)
    return out


def _stored_number(text: str):
    """Whole numbers stay whole numbers (like the bundled lookups), others stay normalised text."""
    return int(text) if "." not in text else text


def _stored_field(row: dict, old: dict) -> dict:
    out = {**old}
    for k in ("label", "min", "max", "options"):
        out.pop(k, None)
    out.update({k: row[k] for k in ("key", "kind") if row.get(k)})
    if row.get("label"):
        out["label"] = row["label"]
    for k in ("min", "max"):
        if row.get(k) is not None:
            out[k] = row[k]
    if row.get("kind") == "choice":
        out["options"] = [{k: v for k, v in o.items() if v} for o in row.get("options") or []]
    return out


def _store(settings: dict, key: str, value, old_settings: dict):
    if key == "fields":
        old = {
            f.get("key"): f
            for f in (
                old_settings.get("fields") if isinstance(old_settings.get("fields"), list) else []
            )
            if isinstance(f, dict) and isinstance(f.get("key"), str)
        }
        settings["fields"] = [_stored_field(r, old.get(r["key"], {})) for r in value]
    elif key == "values":
        settings["values"] = [_stored_number(r["value"]) for r in value]
    else:
        settings[key] = value


def _read_int(raw, field: Field):
    if isinstance(raw, bool):
        raise ValueError("Enter a whole number.")
    if isinstance(raw, int):
        value = raw
    else:
        text = "" if raw is None else str(raw).strip()
        if text == "":
            if field.nullable:
                return None
            raise ValueError("Enter a number.")
        if not _WHOLE.fullmatch(text):
            raise ValueError("Enter a whole number.")
        # Judge the digits before converting, without their leading zeros: a very long number would
        # not even convert, and 5000 zeros before a 5 is just 5.
        digits = text.lstrip("-").lstrip("0") or "0"
        if len(digits) > len(str(INT_MAX)):
            raise ValueError(f"Enter a number between -{INT_MAX} and {INT_MAX}.")
        value = int(digits) * (-1 if text.startswith("-") else 1)
    if abs(value) > INT_MAX:
        raise ValueError(f"Enter a number between -{INT_MAX} and {INT_MAX}.")
    return value


def _read_value(raw, field: Field):
    """One typed value, or ValueError with the sentence for the field."""
    kind = field.kind
    if kind == "int":
        return _read_int(raw, field)
    if kind == "decimal":
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            raise ValueError("Enter a number.")
        return decimal_text(parse_decimal(raw))
    if kind == "tick":
        return bool(raw)
    if kind == "text":
        return "" if raw is None else str(raw).strip()
    if kind == "select":
        value = "" if raw is None else str(raw)
        if value == "" and field.nullable:
            return value
        if value not in flat_choices(field.choices):
            raise ValueError("Choose one of the options.")
        return value
    return _read_rows(raw, field)


def _read_rows(raw, field: Field):
    if not isinstance(raw, list) or not all(isinstance(r, dict) for r in raw):
        raise ValueError("The rows are not valid.")
    if len(raw) < field.min_rows:
        raise ValueError("Add at least one row.")
    if len(raw) > MAX_ROWS:
        raise ValueError(f"Use at most {MAX_ROWS} rows.")
    rows, seen = [], set()
    for number, row in enumerate(raw, 1):
        out = {}
        for col in field.columns:
            if col.shows and not all(out.get(k) in v for k, v in col.shows.items()):
                continue  # a column that does not apply to this row is neither read nor kept
            try:
                out[col.key] = _read_value(row.get(col.key), col)
            except ValueError as error:
                raise ValueError(f"Row {number}: {error}") from None
        if field.key in ("fields", "options", "entries", "questions"):
            if not out["key"]:
                raise ValueError(f"Row {number} needs a key.")
            if "/" in out["key"] or "." in out["key"]:
                raise ValueError(f"Row {number}: a key cannot contain “/” or “.”.")
            if out["key"] in seen:
                raise ValueError(f"“{out['key']}” appears twice; each row needs its own key.")
            seen.add(out["key"])
            if out.get("kind") == "choice" and not out["options"]:
                raise ValueError(f"Row {number}: a choice needs at least one option.")
        rows.append(out)
    return rows


def read_settings(item: dict, values: dict, choices=None) -> tuple[dict, dict[str, str]]:
    """Read the pop-up's ``values`` for a node or a link.

    Returns ``({"label", "settings"}, errors)`` for a node and ``({"settings"}, errors)`` for a
    link (its name is ``settings["label"]``). Settings the form does not show are kept as they were.
    """
    is_link = "from" in item
    old = item.get("settings") if isinstance(item.get("settings"), dict) else {}
    fields = link_fields(item) if is_link else fields_for(item, choices)
    errors: dict[str, str] = {}
    settings = dict(old)
    label = item.get("label", "")
    for f in fields:
        if f.key not in values:
            continue
        try:
            value = _read_value(values[f.key], f)
            if f.key == "label" and not is_link and not value:
                raise ValueError("Give it a name.")
            if f.key == "max" and item.get("type") == "capped" and value < 1:
                raise ValueError("Enter a highest value of at least 1.")
            if item.get("type") == "trim" and f.key in ("drop", "from") and value < 1:
                raise ValueError("Enter a whole number of at least 1.")
            if item.get("type") == "round" and f.key == "decimals" and not 0 <= value <= 6:
                raise ValueError("Enter a number from 0 to 6.")
            if f.key == "break_years" and not 1 <= value <= 100:
                raise ValueError("Enter a number of years from 1 to 100.")
            if f.key == "league" and f.kind == "text" and not value:
                raise ValueError("Enter “election”, “any” or the key of a league.")
        except ValueError as error:
            errors[f.key] = str(error)
            continue
        if f.key == "label" and not is_link:
            label = value
        elif f.key == "label":
            if value:
                settings["label"] = value
            else:
                settings.pop("label", None)
        else:
            _store(settings, f.key, value, old)
    if is_link:
        return {"settings": settings}, errors
    return {"label": label, "settings": settings}, errors
