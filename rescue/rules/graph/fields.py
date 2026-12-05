"""What each pop-up of the rule graph editor asks for, and reading the answers back.

One descriptor list per node type (``fields_for``) drives both the form and ``read_settings``, so
what the form shows is exactly what is validated. ``binds`` is never a field. Unknown settings keys
survive an edit. Values are typed by field kind: ``text``, ``int`` (whole number), ``milli`` (a
decimal typed as ``1.35``, stored as 1350), ``tick`` (bool), ``select`` and ``rows`` (a list of
dicts keyed by the columns).
"""

import re
from dataclasses import dataclass

from rescue.rules import map_items
from rescue.rules.graph import model
from rescue.rules.graph.units import from_milli, to_milli

_WHOLE = re.compile(r"-?\d+")


@dataclass(frozen=True)
class Field:
    key: str
    label: str
    kind: str  # text | int | milli | tick | select | rows
    choices: tuple = ()  # (value, label) pairs for select
    help: str = ""
    shows: dict | None = None  # {other field key: [values]}: shown only for those values
    columns: tuple = ()  # rows: the Fields of one row
    nullable: bool = False  # int: empty means "none"


def _int(key, label, **kw):
    return Field(key, label, "int", **kw)


def _select(key, label, choices, **kw):
    return Field(key, label, "select", choices=tuple(choices), **kw)


def _pairs(*values):
    return [(v, v) for v in values]


_CARRIES = [("points", "Points"), ("count", "Count"), ("factor", "Multiplier")]


def _list_fields(node: dict, graph: dict) -> list[dict]:
    """The fields of the list node wired into this node's ``rows`` / ``entries`` port."""
    for link in model.links_to(graph, node.get("id")):
        port = (link.get("to") or {}).get("port")
        if port not in ("rows", "entries"):
            continue
        source = model.node(graph, (link.get("from") or {}).get("node"))
        if source and source.get("type") == "list":
            fields = (source.get("settings") or {}).get("fields")
            return [f for f in fields if isinstance(f, dict)] if isinstance(fields, list) else []
    return []


def _pick(node, graph, key, label, kinds, *, optional=False, **kw):
    choices = [("", "None")] if optional else []
    choices += [
        (f.get("key"), f.get("label") or f.get("key"))
        for f in _list_fields(node, graph)
        if f.get("kind") in kinds and isinstance(f.get("key"), str)
    ]
    return _select(key, label, choices, **kw)


def _row_cols(*cols):
    return tuple(cols)


def _fields(node: dict, graph: dict) -> list[Field]:
    t = node.get("type")
    if t == "tickMap":
        items = [("", "Choose…")] + [
            (i["key"], i["label"]) for i in map_items.BY_LEAGUE.get(graph.get("league"), [])
        ]
        return [
            _select("mapItem", "Map item", items),
            _select(
                "countAs", "Count each as", [("one", "One"), ("number", "The number on the tile")]
            ),
            Field("perRun", "One per run of consecutive tiles", "tick"),
        ]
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
        kinds = _pairs("tick", "count", "capped", "number", "choice")
        return [
            _select(
                "rowsFrom", "Rows come from", [("map", "The map"), ("judge", "Added by the judge")]
            ),
            Field("rowsWhat", "Rows are", "text"),
            Field(
                "fields",
                "Fields",
                "rows",
                columns=_row_cols(
                    Field("key", "Key", "text"),
                    Field("label", "Name", "text"),
                    _select("kind", "Kind", kinds),
                    _select("by", "Filled in by", _pairs("judge", "map")),
                    _int("min", "Lowest", nullable=True),
                    Field("max", "Highest (number or field)", "text"),
                ),
            ),
        ]
    if t == "fixed" or t == "pointsPer":
        return [_int("points", "Points")]
    if t == "deduction":
        return [_int("pointsOff", "Points off each")]
    if t == "bonus":
        return [_int("constant", "Fixed part")]
    if t == "sum":
        return [_select("carries", "Adds", _CARRIES[:2])]
    if t == "rowCount":
        mode = (node.get("settings") or {}).get("mode")
        kinds = {"sum": ("count", "capped", "number"), "first": ("count", "capped")}.get(
            mode, ("tick",)
        )
        return [
            _select(
                "mode",
                "Count",
                [
                    ("ticked", "Rows ticked"),
                    ("first", "Rows whose field is 1"),
                    ("sum", "Sum of a field"),
                ],
            ),
            _pick(node, graph, "field", "Field", kinds),
        ]
    if t == "table":
        return _table_fields(node, graph)
    if t == "compare":
        return [
            _select("carries", "Compares", _CARRIES[:2]),
            _select("op", "Yes when", [("gt", "above"), ("gte", "at least"), ("lt", "below")]),
            _int("limit", "Limit"),
        ]
    if t == "condition":
        return [
            _select("carries", "Value is", _CARRIES),
            _select("mode", "Needs", [("all", "All of the conditions"), ("any", "Any of them")]),
            _int("otherwise", "Otherwise"),
        ]
    if t in ("floor", "ceiling"):
        return [_int("value", "Lowest" if t == "floor" else "Highest")]
    if t in ("factorConst", "factorCount"):
        return [Field("factorMilli", "Factor (like 1.1)", "milli")]
    if t == "factorList":
        return [
            Field("factorMilli", "Factor for each entry (like 1.4)", "milli"),
            Field("lessMilli", "Factor lowered by this for each lack of progress", "milli"),
            Field("floorMilli", "Never below", "milli"),
            _pick(node, graph, "kindField", "Field with live or dead", ("choice",)),
            _pick(node, graph, "zoneField", "Field with the zone", ("choice",)),
            Field("liveKind", "Value for a live one", "text"),
            Field("deadKind", "Value for a dead one", "text"),
            Field("rightLive", "Zone a live one must be in", "text"),
            Field("rightDead", "Zone a dead one must be in", "text"),
            Field("deadAfterLive", "A dead one counts only after the live ones", "tick"),
        ]
    return []  # tick, rounding, multiply, final: only the name


def _table_fields(node: dict, graph: dict) -> list[Field]:
    only = lambda *values: {"lookup": list(values)}  # noqa: E731
    point = _int("points", "Points")
    return [
        _select(
            "lookup",
            "Points are looked up by",
            [
                ("category", "Category"),
                ("attempt", "Attempt"),
                ("quantity", "Quantity"),
                ("perTile", "Tiles and attempts"),
            ],
        ),
        _pick(node, graph, "rowsWhere", "Only rows where", ("tick",), optional=True),
        Field(
            "by",
            "Category fields",
            "rows",
            shows=only("category"),
            columns=_row_cols(_pick(node, graph, "field", "Field", ("choice",))),
        ),
        Field(
            "tableMap",
            "Points per category (like letter|linear)",
            "rows",
            shows=only("category"),
            columns=_row_cols(Field("key", "Category", "text"), point),
        ),
        _pick(
            node, graph, "field", "Field", ("count", "capped"), shows=only("attempt", "quantity")
        ),
        _pick(
            node,
            graph,
            "capField",
            "Highest per row from",
            ("number", "count"),
            optional=True,
            shows=only("quantity"),
        ),
        _int("totalCap", "Highest in total", nullable=True, shows=only("quantity")),
        Field(
            "tableQty",
            "Points for a quantity (and up)",
            "rows",
            shows=only("quantity"),
            columns=_row_cols(_int("key", "From"), point),
        ),
        _pick(node, graph, "tilesField", "Tiles field", ("number", "count"), shows=only("perTile")),
        _pick(
            node,
            graph,
            "attemptsField",
            "Attempts field",
            ("count", "capped"),
            shows=only("perTile"),
        ),
        Field(
            "tableList",
            "Points per tile by attempt (1st, 2nd, …)",
            "rows",
            shows=only("attempt", "perTile"),
            columns=_row_cols(point),
        ),
    ]


def fields_for(node: dict, graph: dict) -> list[Field]:
    return [Field("label", "Name", "text"), *_fields(node, graph)]


def link_fields(link: dict, graph: dict) -> list[Field]:
    out = [Field("label", "Name", "text")]
    if link.get("type") in ("points", "count"):
        out.append(
            _int("cap", "Highest value passed on", nullable=True, help="Leave empty for no limit.")
        )
    return out


# --- stored settings <-> field values -------------------------------------------------------


def _load(settings: dict, key: str):
    if key in ("rowsFrom", "rowsWhat"):
        return (settings.get("rows") or {}).get("from" if key == "rowsFrom" else "what")
    if key in ("rightLive", "rightDead"):
        return (settings.get("rightZone") or {}).get("live" if key == "rightLive" else "dead")
    table = settings.get("table")
    if key == "by":
        return [{"field": f} for f in settings.get("by") or []]
    if key in ("tableMap", "tableQty"):
        return (
            [{"key": k, "points": v} for k, v in table.items()] if isinstance(table, dict) else []
        )
    if key == "tableList":
        return [{"points": v} for v in table] if isinstance(table, list) else []
    if key == "fields":
        return [
            {**f, "max": f["max"]["field"] if isinstance(f.get("max"), dict) else f.get("max")}
            for f in settings.get("fields") or []
            if isinstance(f, dict)
        ]
    return settings.get(key)


def current_values(node: dict, graph: dict) -> dict:
    """The form's starting values, one per field key (milli fields as decimal text)."""
    settings = node.get("settings") if isinstance(node.get("settings"), dict) else {}
    out = {"label": node.get("label", "")}
    for f in _fields(node, graph):
        value = _load(settings, f.key)
        out[f.key] = from_milli(value) if f.kind == "milli" and isinstance(value, int) else value
    return out


def _store(settings: dict, key: str, value, old_settings: dict):
    if key in ("rowsFrom", "rowsWhat"):
        settings["rows"] = {
            **(settings.get("rows") or {}),
            "from" if key == "rowsFrom" else "what": value,
        }
    elif key in ("rightLive", "rightDead"):
        settings["rightZone"] = {
            **(settings.get("rightZone") or {}),
            "live" if key == "rightLive" else "dead": value,
        }
    elif key == "by":
        settings["by"] = [r["field"] for r in value]
    elif key in ("tableMap", "tableQty"):
        settings["table"] = {r["key"]: r["points"] for r in value}
    elif key == "tableList":
        settings["table"] = [r["points"] for r in value]
    elif key == "fields":
        old = {f.get("key"): f for f in old_settings.get("fields") or [] if isinstance(f, dict)}
        settings["fields"] = [{**old.get(r["key"], {}), **_field_row(r)} for r in value]
    else:
        settings[key] = value


def _field_row(row: dict) -> dict:
    out = {k: row[k] for k in ("key", "label", "kind", "by") if row.get(k) not in (None, "")}
    for k in ("min", "max"):
        out.pop(k, None)
    if row.get("min") is not None:
        out["min"] = row["min"]
    top = row.get("max")
    if isinstance(top, str) and top:
        out["max"] = int(top) if _WHOLE.fullmatch(top) else {"field": top}
    return out


def _read_int(raw, field: Field):
    if isinstance(raw, bool):
        raise ValueError("Enter a whole number.")
    if isinstance(raw, int):
        return raw
    text = "" if raw is None else str(raw).strip()
    if text == "":
        if field.nullable:
            return None
        raise ValueError("Enter a number.")
    if not _WHOLE.fullmatch(text):
        raise ValueError("Enter a whole number.")
    return int(text)


def _read_value(raw, field: Field):
    """One typed value, or ValueError with the sentence for the field."""
    kind = field.kind
    if kind == "int":
        return _read_int(raw, field)
    if kind == "milli":
        if isinstance(raw, int) and not isinstance(raw, bool):
            raw = str(raw)
        if raw is None or str(raw).strip() == "":
            raise ValueError("Enter a number.")
        return to_milli(raw)
    if kind == "tick":
        return bool(raw)
    if kind == "text":
        return "" if raw is None else str(raw).strip()
    if kind == "select":
        value = "" if raw is None else str(raw)
        if field.choices and value not in {c[0] for c in field.choices}:
            raise ValueError("Choose one of the options.")
        if not field.choices and value:
            raise ValueError("Choose one of the options.")
        if not value and ("", "None") not in field.choices:
            raise ValueError("Choose an option.")
        return value
    return _read_rows(raw, field)


def _read_rows(raw, field: Field):
    if not isinstance(raw, list) or not all(isinstance(r, dict) for r in raw):
        raise ValueError("The rows are not valid.")
    rows, seen = [], set()
    for number, row in enumerate(raw, 1):
        out = {}
        for col in field.columns:
            try:
                out[col.key] = _read_value(row.get(col.key), col)
            except ValueError as error:
                raise ValueError(f"Row {number}: {error}") from None
        if "key" in out and field.key in ("tableMap", "tableQty", "fields"):
            if out["key"] in ("", None):
                raise ValueError(f"Row {number} needs a key.")
            if out["key"] in seen:
                raise ValueError(f"“{out['key']}” appears twice; each row needs its own key.")
            seen.add(out["key"])
        if field.key in ("tableMap", "tableQty"):
            out["key"] = str(out["key"])
        rows.append(out)
    return rows


def _visible(field: Field, effective) -> bool:
    return not field.shows or all(effective(k) in v for k, v in field.shows.items())


def read_settings(item: dict, graph: dict, values: dict) -> tuple[dict, dict[str, str]]:
    """Read the pop-up's ``values`` for a node or link.

    Returns ``({"label", "settings"}, errors)`` for a node and ``({"settings"}, errors)`` for a
    link (its name is ``settings["label"]``). Settings the form does not show are kept as they were.
    """
    is_link = "from" in item
    old = item.get("settings") if isinstance(item.get("settings"), dict) else {}
    probe = {**item, "settings": {**old, "mode": values.get("mode", old.get("mode"))}}
    fields = link_fields(item, graph) if is_link else fields_for(probe, graph)
    errors: dict[str, str] = {}
    settings = dict(old)
    label = item.get("label", "")

    def effective(key):
        if key in values:
            return values[key]
        return _load(old, key)

    for f in fields:
        if f.key not in values or not _visible(f, effective):
            continue
        try:
            value = _read_value(values[f.key], f)
            if f.key == "label":
                if not value and not is_link:
                    raise ValueError("Give it a name.")
            elif f.key == "cap":
                if value is not None and value < 1:
                    raise ValueError("Enter a whole number of at least 1, or leave it empty.")
            elif f.key == "max" and item.get("type") == "capped" and value < 1:
                raise ValueError("Enter a highest value of at least 1.")
        except ValueError as error:
            errors[f.key] = str(error)
            continue
        if f.key == "label" and not is_link:
            label = value
        elif f.key in ("label", "cap") and is_link:
            if value in (None, ""):
                settings.pop(f.key, None)
            else:
                settings[f.key] = value
        else:
            _store(settings, f.key, value, old)
    if is_link:
        return {"settings": settings}, errors
    return {"label": label, "settings": settings}, errors
