"""The settings of each node type: what its pop-up asks for, what a stored one may hold, and reading
the answers back.

``SETTINGS`` drives all three (``fields_for``, ``read_settings``, ``stored_problems``), so what the
form shows, what Apply takes and what the graph check accepts are the same. ``binds`` is never a
field. Unknown settings keys survive an edit, and stored settings of the wrong kind never raise.
Values are typed by field kind: ``text``, ``int`` (whole number), ``decimal`` (a number of up to 6
decimals typed as ``1.4``, stored as normalised text), ``select`` and ``rows`` (a list of dicts
keyed by the columns; a column may itself be ``rows``, and may show only for some value of an
earlier column of its row).
"""

import re
from collections.abc import Iterator
from dataclasses import dataclass, replace

from core.rule_graph.units import (
    INT_MAX,
    MAX_DECIMALS,
    MAX_ROWS,
    decimal_text,
    parse_decimal,
    whole,
)
from core.web.widgets import PickGroup

_WHOLE = re.compile(r"-?\d+")


@dataclass(frozen=True)
class Field:
    key: str
    label: str
    kind: str  # text | int | decimal | select | rows
    choices: tuple = ()  # (value, label) pairs for select
    help: str = ""
    shows: dict | None = None  # rows column only: {earlier column key: [values]}
    columns: tuple = ()  # rows: the Fields of one row
    nullable: bool = False  # int, select: empty means "none"
    min_rows: int = 0  # rows: at least this many
    keyed: bool = False  # rows: each needs a key of its own that can be part of a port id
    plain: bool = False  # rows of one column, stored as a list of its values
    limit: tuple = ()  # (what the value must pass, the sentence when it does not)
    required: bool = False  # a stored node without it is a problem (else the engine has a default)
    hidden: bool = False  # not in the pop-up: another setting's pick writes it


def _int(key, label, **kw):
    return Field(key, label, "int", **kw)


def _select(key, label, choices, **kw):
    return Field(key, label, "select", choices=tuple(choices), **kw)


def _are_numbers(text) -> bool:
    items = [t for t in text.split(",") if t.strip()]
    try:
        return len(items) <= MAX_ROWS and all(parse_decimal(t) is not None for t in items)
    except ValueError:
        return False


#: ``{op: (sign, words)}`` of a Compare node.
OPS = {
    "gt": (">", "a is more than b"),
    "gte": ("≥", "a is at least b"),
    "lt": ("<", "a is less than b"),
    "lte": ("≤", "a is at most b"),
    "eq": ("=", "a equals b"),
}
#: What a typed-in score may hold at most: the column that stores them takes 9999.99.
HAND_MAXIMUM = 1000
_AT_LEAST_ONE = (lambda value: value >= 1, "Enter a whole number of at least 1.")
_KEY = Field("key", "Key", "text")
_NAME = Field("label", "Name", "text")

#: The settings of each node type, in the order of its pop-up. A type without any has only a name.
SETTINGS: dict[str, tuple[Field, ...]] = {
    "count": (
        _int("min", "Lowest", nullable=True, help="Leave empty for no lowest."),
        _int("max", "Highest", nullable=True, help="Leave empty for no highest."),
    ),
    "capped": (
        _int(
            "max",
            "Highest (at least 1)",
            limit=(lambda value: value >= 1, "Enter a highest value of at least 1."),
            required=True,
        ),
    ),
    "time": (_int("limit", "Time limit (seconds)", nullable=True),),
    "list": (
        Field(
            "fields",
            "Fields",
            "rows",
            help="Each field becomes a column of the rows; a choice gets one yes / no per option.",
            keyed=True,
            columns=(
                _KEY,
                _NAME,
                _select(
                    "kind",
                    "Kind",
                    [
                        ("tick", "Tick (yes / no)"),
                        ("count", "Count"),
                        ("capped", "Capped count"),
                        ("number", "Number"),
                        ("choice", "Choice (one of several)"),
                    ],
                ),
                _int("min", "Lowest", nullable=True),
                _int("max", "Highest", nullable=True),
                Field(
                    "options",
                    "Options",
                    "rows",
                    shows={"kind": ["choice"]},
                    keyed=True,
                    columns=(_KEY, _NAME),
                ),
            ),
        ),
    ),
    "number": (
        Field("value", "Number", "decimal", help="Up to 6 decimals, like 1.4.", required=True),
    ),
    "compare": (_select("op", "Yes when", [(op, words) for op, (_sign, words) in OPS.items()]),),
    "lookup": (
        Field(
            "values",
            "Numbers",
            "rows",
            help="One row per index; the first row is index 0. An index below or above takes the first or last.",
            columns=(Field("value", "Number", "decimal"),),
            min_rows=1,
            plain=True,
        ),
    ),
    "round": (
        _int(
            "decimals",
            f"Decimals (0 to {MAX_DECIMALS})",
            limit=(
                lambda value: 0 <= value <= MAX_DECIMALS,
                f"Enter a number from 0 to {MAX_DECIMALS}.",
            ),
        ),
        _select(
            "mode",
            "A half goes",
            [("up", "up (toward the higher number)"), ("even", "to the even number")],
        ),
    ),
    # Scoring graphs
    "assessed": (
        Field(
            "part",
            "Document or interview",
            "text",
            help="Its questions, maximum and name follow the one you pick.",
        ),
        Field(
            "questions",
            "Questions",
            "rows",
            keyed=True,
            hidden=True,
            columns=(_KEY, _NAME, Field("top", "Highest", "decimal")),
        ),
    ),
    "competition": (
        Field(
            "part",
            "Competition",
            "text",
            help="A run stage, the Technical Challenge or the gameplay place.",
        ),
    ),
    "hand": (
        _KEY,
        Field(
            "max",
            "Maximum",
            "decimal",
            limit=(
                lambda value: 0 < value <= HAND_MAXIMUM,
                f"Enter a number above 0 and at most {HAND_MAXIMUM}.",
            ),
        ),
    ),
    "allstages": (
        _select(
            "combine",
            "Combine",
            [("average", "Average of the stages"), ("sum", "Sum of the stages")],
        ),
    ),
    "trim": (
        _int("drop", "Drop this many highest and lowest", limit=_AT_LEAST_ONE),
        _int(
            "from",
            "Only from this many judges",
            help="With fewer judges: the plain average.",
            limit=_AT_LEAST_ONE,
        ),
    ),
    "normalize": (
        _select(
            "mode",
            "Scale",
            [("none", "Keep the value"), ("max", "To the maximum"), ("best", "To the best team")],
        ),
        Field("maximum", "Maximum", "decimal", help="Used when no maximum is wired in."),
        Field("to", "Scale to", "decimal"),
    ),
    "places": (
        Field(
            "top",
            "Points of the first places",
            "text",
            help="Comma separated, like 30, 27, 25.",
            limit=(
                _are_numbers,
                f"Enter at most {MAX_ROWS} numbers with a comma between them, like 30, 27, 25.",
            ),
        ),
        Field(
            "base", "Base", "decimal", help="Later places get the base minus the place, at least 0."
        ),
    ),
    "weighted": (
        _select(
            "mode",
            "Weights are",
            [("percent", "Percent (weights of 100 in all)"), ("points", "Points (plain factors)")],
        ),
        Field(
            "entries",
            "Entries",
            "rows",
            help="Each entry becomes an input; the weight multiplies its value.",
            keyed=True,
            columns=(_KEY, _NAME, Field("weight", "Weight", "decimal")),
        ),
    ),
}

#: The pop-up's fields of a link.
LINK_FIELDS = [_NAME]


def flat_choices(choices) -> list[str]:
    """The values of a grouped choice list: ``(value, label)`` pairs and ``(PickGroup, [pairs])`` groups."""
    values = []
    for value, label in choices:
        if isinstance(value, PickGroup):
            values.extend(flat_choices(label))
        else:
            values.append(value)
    return values


def fields_for(node: dict, choices=None) -> list[Field]:
    """The pop-up's fields; ``choices`` (``{"part": grouped choices}``) turns the part field of
    ``assessed`` and ``competition`` into a pick list."""
    return [
        _NAME,
        *(
            replace(f, kind="select", choices=tuple(choices[f.key]), nullable=True)
            if choices and f.key in choices
            else f
            for f in SETTINGS.get(node["type"], ())
            if not f.hidden
        ),
    ]


# --- stored settings <-> field values -------------------------------------------------------


def _form_value(value, field: Field):
    """A stored setting as its field shows it; garbage shows as empty."""
    if field.kind == "rows":
        rows = value if isinstance(value, list) else []
        if field.plain:
            rows = [{field.columns[0].key: v} for v in rows]
        return [
            {c.key: _form_value(r.get(c.key), c) for c in field.columns}
            for r in rows
            if isinstance(r, dict)
        ]
    if field.kind == "int":
        return whole(value)
    if field.kind == "decimal":
        return str(value) if isinstance(value, str) or whole(value) is not None else ""
    return value if isinstance(value, str) else ""


def current_values(node: dict) -> dict:
    """The form's starting values, one per field key."""
    settings = node["settings"]
    if node["type"] == "round":  # stored without settings before they existed
        settings = {"decimals": 0, "mode": "up", **settings}
    fields = {f.key: _form_value(settings.get(f.key), f) for f in fields_for(node)}
    return {**fields, "label": node.get("label", "")}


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


def _stored(field: Field, value, old):
    """A value ``read_value`` gave, as it is stored; ``old``: the setting before the edit."""
    if field.plain:
        return [_stored_number(row[field.columns[0].key]) for row in value]
    if field.key == "fields":
        known = {
            f["key"]: f
            for f in (old if isinstance(old, list) else [])
            if isinstance(f, dict) and isinstance(f.get("key"), str)
        }
        return [_stored_field(row, known.get(row["key"], {})) for row in value]
    return value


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


def read_value(raw, field: Field, *, stored=False):
    """One typed value, or ValueError with the sentence for the field. With ``stored`` it is a value of
    a stored graph, which must also have the type the pop-up stores: "5" is no whole number there."""
    kind = field.kind
    if kind == "rows":
        return _read_rows(raw, field, stored)
    if kind == "int":
        if stored and raw is not None and whole(raw) is None:
            raise ValueError(f"“{field.key}” must be a whole number.")
        value = _read_int(raw, field)
    elif kind == "decimal":
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            raise ValueError("Enter a number.")
        value = parse_decimal(raw)
    elif kind == "select":
        value = "" if raw is None else str(raw)
        if value not in flat_choices(field.choices) and (value or not field.nullable):
            raise ValueError("Choose one of the options.")
    else:
        if stored and not isinstance(raw, str):
            raise ValueError(f"“{field.key}” must be text.")
        value = "" if raw is None else str(raw).strip()
    if field.limit and not field.limit[0](value):
        raise ValueError(field.limit[1])
    return decimal_text(value) if kind == "decimal" else value


def _read_rows(raw, field: Field, stored: bool) -> list[dict]:
    if field.plain and stored and isinstance(raw, list):
        raw = [{field.columns[0].key: value} for value in raw]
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
                cell = row.get(col.key, None if col.nullable else "")
                out[col.key] = read_value(cell, col, stored=stored)
            except ValueError as error:
                raise ValueError(f"Row {number}: {error}") from None
        if field.keyed:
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


def stored_problems(node: dict) -> Iterator[tuple[str, str]]:
    """``(setting key, sentence)`` for each stored setting of ``node`` its pop-up would refuse."""
    settings = node["settings"]
    for field in SETTINGS.get(node["type"], ()):
        if field.key in settings or field.required:
            try:
                read_value(settings.get(field.key), field, stored=True)
            except ValueError as error:
                yield field.key, str(error)


def read_settings(item: dict, values: dict, choices=None) -> tuple[dict, dict[str, str]]:
    """Read the pop-up's ``values`` for a node or a link.

    Returns ``({"label", "settings"}, errors)`` for a node and ``({"settings"}, errors)`` for a
    link (its name is ``settings["label"]``). Settings the form does not show are kept as they were.
    """
    is_link = "from" in item
    settings = dict(item.get("settings", {}))
    errors: dict[str, str] = {}
    label = item.get("label", "")
    for f in LINK_FIELDS if is_link else fields_for(item, choices):
        if f.key not in values:
            continue
        try:
            value = read_value(values[f.key], f)
            if f is _NAME and not is_link and not value:
                raise ValueError("Give it a name.")
        except ValueError as error:
            errors[f.key] = str(error)
            continue
        if f is not _NAME:
            settings[f.key] = _stored(f, value, settings.get(f.key))
        elif not is_link:
            label = value
        elif value:
            settings["label"] = value
        else:
            settings.pop("label", None)
    if is_link:
        return {"settings": settings}, errors
    return {"label": label, "settings": settings}, errors
