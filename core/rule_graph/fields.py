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

from django.utils.translation import gettext, pgettext_lazy
from django.utils.translation import gettext_lazy as _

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
    ("tick", _("Tick (yes / no)")),
    ("count", pgettext_lazy("rule graph", "Count")),
    ("capped", _("Capped count")),
    ("number", pgettext_lazy("rule graph", "Number")),
    ("choice", _("Choice (one of several)")),
]
OPS = [
    ("gt", _("a is more than b")),
    ("gte", _("a is at least b")),
    ("lt", _("a is less than b")),
    ("lte", _("a is at most b")),
    ("eq", _("a equals b")),
]
_OPTIONS = Field(
    "options",
    pgettext_lazy("rule graph", "Options"),
    "rows",
    shows={"kind": ["choice"]},
    columns=(
        Field("key", pgettext_lazy("rule graph", "Key"), "text"),
        Field("label", _("Name"), "text"),
    ),
)


NORMALIZE_MODES = [
    ("none", _("Keep the value")),
    ("max", _("To the maximum")),
    ("best", _("To the best team")),
]
WEIGHT_MODES = [
    ("percent", _("Percent (weights of 100 in all)")),
    ("points", _("Points (plain factors)")),
]
ROUND_MODES = [("up", _("up (toward the higher number)")), ("even", _("to the even number"))]
COMBINES = [("average", _("Average of the stages")), ("sum", _("Sum of the stages"))]


PART_FIELDS = {
    "assessed": (
        _("Document or interview"),
        _("Its questions, maximum and name follow the one you pick."),
    ),
    "competition": (
        _("Competition"),
        _("A run stage, the Technical Challenge or the gameplay place."),
    ),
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
            _int("drop", _("Drop this many highest and lowest")),
            _int(
                "from",
                _("Only from this many judges"),
                help=_("With fewer judges: the plain average."),
            ),
        ]
    if t == "normalize":
        return [
            _select("mode", pgettext_lazy("rule graph", "Scale"), NORMALIZE_MODES),
            Field(
                "maximum",
                pgettext_lazy("rule graph", "Maximum"),
                "decimal",
                help=_("Used when no maximum is wired in."),
            ),
            Field("to", _("Scale to"), "decimal"),
        ]
    if t == "places":
        return [
            Field(
                "top",
                _("Points of the first places"),
                "text",
                help=_("Comma separated, like 30, 27, 25."),
            ),
            Field(
                "base",
                pgettext_lazy("rule graph", "Base"),
                "decimal",
                help=_("Later places get the base minus the place, at least 0."),
            ),
        ]
    if t == "weighted":
        return [
            _select("mode", _("Weights are"), WEIGHT_MODES),
            Field(
                "entries",
                pgettext_lazy("rule graph", "Entries"),
                "rows",
                help=_("Each entry becomes an input; the weight multiplies its value."),
                columns=(
                    Field("key", pgettext_lazy("rule graph", "Key"), "text"),
                    Field("label", _("Name"), "text"),
                    Field("weight", pgettext_lazy("rule graph", "Weight"), "decimal"),
                ),
            ),
        ]
    if t == "round":
        return [
            _int("decimals", _("Decimals (0 to 6)")),
            _select("mode", _("A half goes"), ROUND_MODES),
        ]
    if t in PART_FIELDS:
        label, help = PART_FIELDS[t]
        return [_part_field(label, help, choices)]
    if t == "hand":
        return [
            Field("key", pgettext_lazy("rule graph", "Key"), "text"),
            Field("max", pgettext_lazy("rule graph", "Maximum"), "decimal"),
        ]
    if t == "allstages":
        return [_select("combine", pgettext_lazy("rule graph", "Combine"), COMBINES)]
    return None


def _fields(node: dict, choices=None) -> list[Field]:
    t = node.get("type")
    if (scoring := _scoring_fields(t, choices)) is not None:
        return scoring
    if t == "count":
        return [
            _int("min", _("Lowest"), nullable=True, help=_("Leave empty for no lowest.")),
            _int("max", _("Highest"), nullable=True, help=_("Leave empty for no highest.")),
        ]
    if t == "capped":
        return [_int("max", _("Highest (at least 1)"))]
    if t == "time":
        return [_int("limit", _("Time limit (seconds)"), nullable=True)]
    if t == "list":
        return [
            Field(
                "fields",
                pgettext_lazy("rule graph", "Fields"),
                "rows",
                help=_(
                    "Each field becomes a column of the rows; a choice gets one yes / no per option."
                ),
                columns=(
                    Field("key", pgettext_lazy("rule graph", "Key"), "text"),
                    Field("label", _("Name"), "text"),
                    _select("kind", pgettext_lazy("rule graph", "Kind"), KIND_CHOICES),
                    _int("min", _("Lowest"), nullable=True),
                    _int("max", _("Highest"), nullable=True),
                    _OPTIONS,
                ),
            )
        ]
    if t == "number":
        return [
            Field(
                "value",
                pgettext_lazy("rule graph", "Number"),
                "decimal",
                help=_("Up to 6 decimals, like 1.4."),
            )
        ]
    if t == "compare":
        return [_select("op", _("Yes when"), OPS)]
    if t == "lookup":
        return [
            Field(
                "values",
                pgettext_lazy("rule graph", "Numbers"),
                "rows",
                help=_(
                    "One row per index; the first row is index 0. An index below or above takes the first or last."
                ),
                columns=(Field("value", pgettext_lazy("rule graph", "Number"), "decimal"),),
                min_rows=1,
            )
        ]
    return []  # every other node: only the name


def fields_for(node: dict, choices=None) -> list[Field]:
    """The pop-up's fields; ``choices`` (``{"part": grouped choices}``) turns the part field of
    ``assessed`` and ``competition`` into a pick list."""
    return [Field("label", _("Name"), "text"), *_fields(node, choices)]


def link_fields(link: dict) -> list[Field]:
    return [Field("label", _("Name"), "text")]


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


def _range_text() -> str:
    return gettext("Enter a number between -%(limit)s and %(limit)s.") % {"limit": INT_MAX}


def _read_int(raw, field: Field):
    if isinstance(raw, bool):
        raise ValueError(gettext("Enter a whole number."))
    if isinstance(raw, int):
        value = raw
    else:
        text = "" if raw is None else str(raw).strip()
        if text == "":
            if field.nullable:
                return None
            raise ValueError(gettext("Enter a number."))
        if not _WHOLE.fullmatch(text):
            raise ValueError(gettext("Enter a whole number."))
        # Judge the digits before converting, without their leading zeros: a very long number would
        # not even convert, and 5000 zeros before a 5 is just 5.
        digits = text.lstrip("-").lstrip("0") or "0"
        if len(digits) > len(str(INT_MAX)):
            raise ValueError(_range_text())
        value = int(digits) * (-1 if text.startswith("-") else 1)
    if abs(value) > INT_MAX:
        raise ValueError(_range_text())
    return value


def _read_value(raw, field: Field):
    """One typed value, or ValueError with the sentence for the field."""
    kind = field.kind
    if kind == "int":
        return _read_int(raw, field)
    if kind == "decimal":
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            raise ValueError(gettext("Enter a number."))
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
            raise ValueError(gettext("Choose one of the options."))
        return value
    return _read_rows(raw, field)


def _read_rows(raw, field: Field):
    if not isinstance(raw, list) or not all(isinstance(r, dict) for r in raw):
        raise ValueError(gettext("The rows are not valid."))
    if len(raw) < field.min_rows:
        raise ValueError(gettext("Add at least one row."))
    if len(raw) > MAX_ROWS:
        raise ValueError(gettext("Use at most %(count)s rows.") % {"count": MAX_ROWS})
    rows, seen = [], set()
    for number, row in enumerate(raw, 1):
        out = {}
        for col in field.columns:
            if col.shows and not all(out.get(k) in v for k, v in col.shows.items()):
                continue  # a column that does not apply to this row is neither read nor kept
            try:
                out[col.key] = _read_value(row.get(col.key), col)
            except ValueError as error:
                raise ValueError(
                    gettext("Row %(number)s: %(problem)s") % {"number": number, "problem": error}
                ) from None
        if field.key in ("fields", "options", "entries", "questions"):
            if not out["key"]:
                raise ValueError(gettext("Row %(number)s needs a key.") % {"number": number})
            if "/" in out["key"] or "." in out["key"]:
                raise ValueError(
                    gettext("Row %(number)s: a key cannot contain “/” or “.”.") % {"number": number}
                )
            if out["key"] in seen:
                raise ValueError(
                    gettext("“%(key)s” appears twice; each row needs its own key.")
                    % {"key": out["key"]}
                )
            seen.add(out["key"])
            if out.get("kind") == "choice" and not out["options"]:
                raise ValueError(
                    gettext("Row %(number)s: a choice needs at least one option.")
                    % {"number": number}
                )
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
                raise ValueError(gettext("Give it a name."))
            if f.key == "max" and item.get("type") == "capped" and value < 1:
                raise ValueError(gettext("Enter a highest value of at least 1."))
            if item.get("type") == "trim" and f.key in ("drop", "from") and value < 1:
                raise ValueError(gettext("Enter a whole number of at least 1."))
            if item.get("type") == "round" and f.key == "decimals" and not 0 <= value <= 6:
                raise ValueError(gettext("Enter a number from 0 to 6."))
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
