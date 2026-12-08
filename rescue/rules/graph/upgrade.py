"""Stored rule graphs of version 1 and 2 as the same rule in version 3 (generic math nodes).

Version 1 -> 2: ``tickMap`` is ``ticks``; ``mapItem``, a list's ``rows`` source and a list field's
``by`` are gone. Version 2 -> 3: every Rescue-specific node (Points per, Deduction, Bonus, Sum, Fixed
points, Floor, Ceiling, Rounding, Condition, Compare, Table, Count rows, the three Factor nodes and
Multiply) becomes a few generic nodes with the ids ``<old id>.<part>``; the old output port is the
sub-graph's ``.out`` node (or ``.units``), the old input ports are its input nodes, a link ``cap``
is a Lowest node on that wire. The input nodes, their ids and ``binds`` are kept as they are.

``upgrade`` never changes its argument and never raises on a graph it cannot make sense of: parts
it cannot convert stay as they were and the check reports them.
"""

import copy
import itertools
import math

from rescue.rules.graph import catalogue
from rescue.rules.graph.units import MAX_ROWS, from_milli

# Old node type -> its output port ids; all the old calculation types.
_OLD_OUTPUTS = {
    "fixed": ("points",), "pointsPer": ("points",), "deduction": ("points",), "bonus": ("points",),
    "sum": ("out",), "compare": ("result",), "condition": ("out",), "floor": ("out",),
    "ceiling": ("out",), "rounding": ("out",), "factorConst": ("factor",),
    "factorCount": ("factor",), "factorList": ("factor",), "multiply": ("out",),
    "rowCount": ("count",), "table": ("points", "units"),
}  # fmt: skip
_LINK_TYPE_OF_OLD = {
    "points": "number",
    "count": "number",
    "factor": "number",
    "time": "number",
}  # when a port is gone
_STEP_X, _STEP_Y = 280, 110
MAX_QUANTITY = 1000  # a quantity table's keys above this are ignored when it is converted


def upgrade(graph: dict) -> dict:
    """A deep copy of a version 1 or 2 graph as a version 3 graph."""
    out = _to_version_2(copy.deepcopy(graph))
    nodes = [n for n in out["nodes"] if isinstance(n, dict)]
    by_id = {n["id"]: n for n in nodes if isinstance(n.get("id"), str)}
    links = [link for link in out["links"] if isinstance(link, dict)]
    ctx = _Context(by_id, links)
    subs = {}
    for n in nodes:
        if _name(n.get("type")) in _OLD_OUTPUTS and _name(n.get("id")) in by_id:
            subs[n["id"]] = _CONVERTERS[n["type"]](_Sub(n, ctx), ctx)
    extra: list[dict] = []
    out["links"] = _links(links, subs, ctx, extra)
    out["nodes"] = [
        part for n in nodes for part in (subs[n["id"]].nodes if _name(n.get("id")) in subs else [n])
    ] + extra
    out["version"] = 3
    _retype(out)
    _round_before_final(out)
    return out


def _to_version_2(graph: dict) -> dict:
    for n in graph["nodes"]:
        settings = n.get("settings")
        if n.get("type") == "tickMap":
            n["type"] = "ticks"
        if not isinstance(settings, dict):
            continue
        settings.pop("mapItem", None)
        if n.get("type") == "list":
            settings.pop("rows", None)
            fields = settings.get("fields")
            for f in fields if isinstance(fields, list) else []:
                if isinstance(f, dict):
                    f.pop("by", None)
    return graph


# Reading the old graph -----------------------------------------------------------------------------


def _end(link: dict, side: str) -> dict:
    end = link.get(side)
    return end if isinstance(end, dict) else {}


def _settings(node: dict) -> dict:
    return node["settings"] if isinstance(node.get("settings"), dict) else {}


def _name(value):
    """``value`` when it can be a dict key (an id or a type), else None."""
    return value if isinstance(value, str) else None


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _text(value) -> str:
    """A setting as the text of a ``number`` node; an old number is a whole number, anything else is 0."""
    return str(value) if _is_int(value) else "0"


class _Context:
    def __init__(self, by_id: dict, links: list[dict]):
        self.by_id = by_id
        self.links = links

    def into(self, node_id, port) -> list[dict]:
        return [
            link
            for link in self.links
            if _end(link, "to").get("node") == node_id and _end(link, "to").get("port") == port
        ]

    def wanted(self, node: dict) -> set:
        """The output ports of ``node`` something is wired from; the first one when nothing is."""
        used = {
            _end(link, "from").get("port")
            for link in self.links
            if _end(link, "from").get("node") == node["id"]
        }
        ports = _OLD_OUTPUTS[node["type"]]
        return {p for p in ports if p in used} or {ports[0]}

    def rows_of(self, node_id) -> _Rows | None:
        """The List node wired into ``rows``/``entries`` of an old node, as its columns."""
        for port in ("rows", "entries"):
            for link in self.into(node_id, port):
                source = self.by_id.get(_end(link, "from").get("node"))
                if source and source.get("type") == "list":
                    return _Rows(source)
        return None


class _Rows:
    """The columns of one List node."""

    def __init__(self, node: dict):
        self.node = node
        self.fields = {f["key"]: f for f in catalogue.list_fields(node)}
        self.ports = catalogue.ports_of(node)

    def col(self, key, option=None):
        if not _name(key) or (option is not None and not _name(option)):
            return None
        return (self.node["id"], f"{key}.{option}" if option is not None else key)

    def field(self, key) -> dict:
        return self.fields.get(key) or {} if _name(key) else {}

    def options(self, key) -> list[str]:
        field = self.field(key)
        options = field.get("options") if field.get("kind") == "choice" else None
        return [
            o["key"]
            for o in (options if isinstance(options, list) else [])
            if isinstance(o, dict) and isinstance(o.get("key"), str) and o["key"]
        ]

    def any_column(self):
        return self.ports[0] if self.ports else None


# Building the sub-graph of one old node --------------------------------------------------------------


class _Sub:
    def __init__(self, old: dict, ctx: _Context):
        self.old = old
        self.settings = _settings(old)
        self.label = old.get("label") or old.get("type")
        self.wanted = ctx.wanted(old)
        self.rows = ctx.rows_of(old["id"])
        self.nodes: list[dict] = []
        self.links: list[dict] = []
        self.inputs: dict[str, list[tuple]] = {}  # old input port -> (node id, port) it feeds
        self.outputs: dict[str, tuple] = {}  # old output port -> (node id, port) it comes from
        self.primary = ""
        self._numbers: dict[str, str] = {}

    def add(self, part, type, label, **settings) -> str:
        node = catalogue.new_node(type, f"{self.old['id']}.{part}", label=label)
        node["settings"].update(settings)
        self.nodes.append(node)
        return node["id"]

    def number(self, value, label="") -> str:
        """The ``number`` node of ``value`` (made once per sub-graph)."""
        text = _text(value) if _is_int(value) else str(value)
        if text not in self._numbers:
            part = "zero" if text == "0" else "n" + text.replace("-", "minus").replace(".", "_")
            self._numbers[text] = self.add(part, "number", label or text, value=text)
        return self._numbers[text]

    def wire(self, src, dst) -> None:
        if src is None or dst is None:
            return
        link_id = f"{self.old['id']}.w{len(self.links) + 1}"
        self.links.append(
            {
                "id": link_id,
                "from": {"node": src[0], "port": src[1]},
                "to": {"node": dst[0], "port": dst[1]},
            }
        )

    def feed(self, old_port, node_id, port) -> None:
        self.inputs.setdefault(old_port, []).append((node_id, port))

    def finish(self, primary: str, **outputs) -> _Sub:
        """``primary``: the node that keeps the old node's place; ``outputs``: old port -> (node, port).
        Parts that only feed an output nothing is wired from are dropped."""
        self.outputs.update(outputs)
        self.outputs = {p: o for p, o in self.outputs.items() if p in self.wanted}
        self._prune()
        if primary not in {n["id"] for n in self.nodes}:
            primary = next(iter(self.outputs.values()))[0]
        self.primary = primary
        origin = self.old.get("pos")
        if isinstance(origin, dict) and all(_is_number(origin.get(k)) for k in ("x", "y")):
            others = [n for n in self.nodes if n["id"] != primary]
            for n in self.nodes:
                if n["id"] == primary:
                    n["pos"] = {"x": origin["x"], "y": origin["y"]}
            for j, n in enumerate(others):
                n["pos"] = {
                    "x": origin["x"] - _STEP_X * (1 + j // 3),
                    "y": origin["y"] + _STEP_Y * (j % 3),
                }
        for link in self.links:
            link["type"] = _link_type(self.nodes, link)
        return self

    def _prune(self) -> None:
        feeds = {node_id for node_id, _port in self.outputs.values()}
        stack = list(feeds)
        while stack:
            current = stack.pop()
            for link in self.links:
                source = link["from"]["node"]
                if link["to"]["node"] == current and source not in feeds:
                    feeds.add(source)
                    stack.append(source)
        self.nodes = [n for n in self.nodes if n["id"] in feeds]
        self.links = [x for x in self.links if x["to"]["node"] in feeds]
        self.inputs = {
            port: [t for t in targets if t[0] in feeds] for port, targets in self.inputs.items()
        }


def _is_number(value) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value)


def _link_type(nodes: list[dict], link: dict) -> str:
    by_id = {n["id"]: n for n in nodes}
    src = by_id.get(link["from"]["node"])
    port = catalogue.port_of(src, link["from"]["port"]) if src else None
    return port.type if port else "number"


# The old calculation nodes ----------------------------------------------------------------------------


def _fixed(sub: _Sub, ctx) -> _Sub:
    out = sub.add("out", "number", sub.label, value=_text(sub.settings.get("points")))
    return sub.finish(out, points=(out, "value"))


def _points_per(sub: _Sub, ctx) -> _Sub:
    each = sub.add(
        "each", "number", f"{_text(sub.settings.get('points'))} points each",
        value=_text(sub.settings.get("points")),
    )  # fmt: skip
    out = sub.add("out", "multiply", sub.label)
    sub.wire((each, "value"), (out, "factors"))
    sub.feed("count", out, "factors")
    return sub.finish(out, points=(out, "out"))


def _deduction(sub: _Sub, ctx) -> _Sub:
    off = sub.settings.get("pointsOff")
    minus = sub.add(
        "each", "number", f"minus {_text(off)} each", value=_text(-off if _is_int(off) else 0)
    )
    out = sub.add("out", "multiply", sub.label)
    sub.wire((minus, "value"), (out, "factors"))
    sub.feed("count", out, "factors")
    return sub.finish(out, points=(out, "out"))


def _bonus(sub: _Sub, ctx) -> _Sub:
    constant = sub.settings.get("constant")
    has_terms = bool(ctx.into(sub.old["id"], "terms"))
    if not has_terms or constant:
        part = sub.add(
            "constant", "number", f"{_text(constant)} to start with", value=_text(constant)
        )
        if not has_terms:
            return sub.finish(part, points=(part, "value"))
    out = sub.add("out", "add", sub.label)
    if constant:
        sub.wire((part, "value"), (out, "terms"))
    sub.feed("terms", out, "terms")
    return sub.finish(out, points=(out, "out"))


def _sum(sub: _Sub, ctx) -> _Sub:
    out = sub.add("out", "add", sub.label)
    sub.feed("terms", out, "terms")
    return sub.finish(out, out=(out, "out"))


def _compare(sub: _Sub, ctx) -> _Sub:
    op = sub.settings.get("op")
    limit = sub.add(
        "limit", "number", f"limit {_text(sub.settings.get('limit'))}",
        value=_text(sub.settings.get("limit")),
    )  # fmt: skip
    out = sub.add("out", "compare", sub.label, op=op if op in ("gt", "gte", "lt") else "gt")
    sub.wire((limit, "value"), (out, "b"))
    sub.feed("value", out, "a")
    return sub.finish(out, result=(out, "result"))


def _condition(sub: _Sub, ctx) -> _Sub:
    factor = sub.settings.get("carries") == "factor"
    otherwise = sub.settings.get("otherwise")
    value = otherwise if _is_int(otherwise) else (1 if factor else 0)
    if len(ctx.into(sub.old["id"], "if")) == 1:
        holds = None
    else:
        any_mode = sub.settings.get("mode") == "any"
        holds = sub.add(
            "holds", "or" if any_mode else "and", "any of these" if any_mode else "all of these"
        )
    other = sub.add("otherwise", "number", f"{_text(value)} otherwise", value=_text(value))
    out = sub.add("out", "if", sub.label)
    sub.wire((other, "value"), (out, "else"))
    sub.feed("value", out, "then")
    if holds:
        sub.wire((holds, "result"), (out, "condition"))
        sub.feed("if", holds, "inputs")
    else:
        sub.feed("if", out, "condition")
    return sub.finish(out, out=(out, "out"))


def _floor_or_ceiling(kind: str):
    def convert(sub: _Sub, ctx) -> _Sub:
        limit = sub.add("limit", "number", f"{_text(sub.settings.get('value'))}", value=_text(sub.settings.get("value")))  # fmt: skip
        out = sub.add("out", "max" if kind == "floor" else "min", sub.label)
        sub.wire((limit, "value"), (out, "values"))
        sub.feed("in", out, "values")
        return sub.finish(out, out=(out, "out"))

    return convert


def _rounding(sub: _Sub, ctx) -> _Sub:
    out = sub.add("out", "round", sub.label)
    sub.feed("in", out, "in")
    return sub.finish(out, out=(out, "out"))


def _thousandths(value, default=0) -> str:
    """Thousandths (1400) as the text of a number (``"1.4"``)."""
    return from_milli(value if _is_int(value) else default)


def _milli(sub: _Sub) -> str:
    milli = sub.settings.get("factorMilli")  # a stored 0 is a factor of 0
    return _thousandths(1000 if milli is None else milli, 1000)


def _factor_const(sub: _Sub, ctx) -> _Sub:
    out = sub.add("out", "number", sub.label, value=_milli(sub))
    return sub.finish(out, factor=(out, "value"))


def _factor_count(sub: _Sub, ctx) -> _Sub:
    base = sub.add("base", "number", f"{_milli(sub)} each", value=_milli(sub))
    out = sub.add("out", "power", sub.label)
    sub.wire((base, "value"), (out, "base"))
    sub.feed("count", out, "exponent")
    return sub.finish(out, factor=(out, "out"))


def _factor_list(sub: _Sub, ctx) -> _Sub:
    s, rows = sub.settings, sub.rows
    right_zone = s.get("rightZone") if isinstance(s.get("rightZone"), dict) else {}
    live, dead = _name(s.get("liveKind")), _name(s.get("deadKind"))
    after_live = bool(s.get("deadAfterLive"))
    port_ids = {p.id for p in rows.ports} if rows else set()
    right = {}
    # A fixed order (live, dead, then the rest by name): a stored dict comes back from the
    # database with its keys in any order, and the converted graph (and its hash) must not follow.
    order = [k for k in (live, dead) if k in right_zone]
    order += sorted(k for k in right_zone if k not in order)
    for kind in order:
        zone = right_zone[kind]
        kind_col = rows.col(s.get("kindField"), kind) if rows else None
        zone_col = rows.col(s.get("zoneField"), zone) if rows else None
        if (
            not (kind_col and zone_col)
            or kind_col[1] not in port_ids
            or zone_col[1] not in port_ids
        ):
            continue
        node = sub.add(f"right_{kind}", "and", f"{kind}, put in the {zone} zone")
        sub.wire(kind_col, (node, "inputs"))
        sub.wire(zone_col, (node, "inputs"))
        right[kind] = node
    if after_live and live in right and dead in right and live != dead:
        before = sub.add("before", "running_count", f"{live} victims counted before")
        sub.wire((right[live], "result"), (before, "in"))
        enough = sub.add("enough", "compare", f"enough {live} victims counted", op="gte")
        sub.wire((before, "out"), (enough, "a"))
        sub.feed("needed", enough, "b")
        dead_ok = sub.add("dead_ok", "and", f"{dead}, after the {live} ones")
        sub.wire((right[dead], "result"), (dead_ok, "inputs"))
        sub.wire((enough, "result"), (dead_ok, "inputs"))
        counting = [dead_ok if k == dead else right[k] for k in right]
        counting = [(n, "result") for n in counting]
    else:
        counting = [(n, "result") for n in right.values()]
    if len(counting) == 1:
        counted_in = counting[0]
    else:
        counts = sub.add("counts", "or", "victims that count")
        for src in counting:
            sub.wire(src, (counts, "inputs"))
        counted_in = (counts, "result")
    counted = sub.add("counted", "count_yes", "How many count")
    sub.wire(counted_in, (counted, "in"))
    milli, less, floor = (
        s[k] if _is_int(s.get(k)) else 0 for k in ("factorMilli", "lessMilli", "floorMilli")
    )
    if less > 0:
        start = sub.add("start", "number", f"start at {from_milli(milli)}", value=from_milli(milli))
        step = sub.add("step", "number", f"{from_milli(less)} less each", value=from_milli(less))
        lack = sub.add("lack", "multiply", "Taken off")
        sub.wire((step, "value"), (lack, "factors"))
        sub.feed("less", lack, "factors")
        reduced = sub.add("reduced", "subtract", "Reduced factor")
        sub.wire((start, "value"), (reduced, "a"))
        sub.wire((lack, "out"), (reduced, "b"))
        lowest = sub.add(
            "floor", "number", f"never below {from_milli(floor)}", value=from_milli(floor)
        )
        factor = sub.add("factor", "max", "Factor for each")
        sub.wire((reduced, "out"), (factor, "values"))
        sub.wire((lowest, "value"), (factor, "values"))
        base = (factor, "out")
    else:
        flat = sub.add("factor", "number", "Factor for each", value=from_milli(max(milli, floor)))
        base = (flat, "value")
    out = sub.add("out", "power", sub.label)
    sub.wire(base, (out, "base"))
    sub.wire((counted, "out"), (out, "exponent"))
    return sub.finish(out, factor=(out, "out"))


def _multiply(sub: _Sub, ctx) -> _Sub:
    out = sub.add("out", "multiply", sub.label)
    sub.feed("points", out, "factors")
    sub.feed("factors", out, "factors")
    return sub.finish(out, out=(out, "out"))


# Count rows and Table ----------------------------------------------------------------------------------


def _row_count(sub: _Sub, ctx) -> _Sub:
    s, rows = sub.settings, sub.rows
    col = rows.col(s.get("field")) if rows else None
    mode = s.get("mode")
    if mode == "sum":
        out = sub.add("out", "sum", sub.label)
        sub.wire(col, (out, "in"))
        return sub.finish(out, count=(out, "out"))
    test = None
    if mode == "first":
        test = sub.add("test", "compare", "First visit", op="eq")
        sub.wire((sub.number(1), "value"), (test, "b"))
    elif rows and rows.field(s.get("field")).get("kind") != "tick":
        test = sub.add("test", "compare", "Not 0", op="gt")
        sub.wire((sub.number(0), "value"), (test, "b"))
    if test:
        sub.wire(col, (test, "a"))
    out = sub.add("out", "count_yes", sub.label)
    sub.wire((test, "result") if test else col, (out, "in"))
    return sub.finish(out, count=(out, "out"))


def _all_rows(sub: _Sub, rows) -> tuple | None:
    """A yes/no column that is yes on every row of the list, or None when it has no column."""
    port = rows.any_column() if rows else None
    if port is None:
        return None
    col = (rows.node["id"], port.id)
    if port.type == "number":
        node = sub.add("rows_all", "compare", "Every row", op="eq")
        sub.wire(col, (node, "a"))
        sub.wire(col, (node, "b"))
        return (node, "result")
    no = sub.add("rows_not", "not", "Not")
    every = sub.add("rows_all", "or", "Every row")
    sub.wire(col, (no, "in"))
    sub.wire(col, (every, "inputs"))
    sub.wire((no, "result"), (every, "inputs"))
    return (every, "result")


def _values(table) -> list:
    """A table's numbers as the ``values`` of a Look up; a table with none gives 0."""
    values = [v if _is_int(v) else 0 for v in table] if isinstance(table, list) else []
    return values or [0]


def _units(sub: _Sub, rows, where) -> None:
    """The ``units`` output: how many rows (of ``where``) counted."""
    if "units" not in sub.wanted:
        return
    column = where or _all_rows(sub, rows)
    out = sub.add("units", "count_yes", f"{sub.label}: rows counted")
    sub.wire(column, (out, "in"))
    sub.outputs["units"] = (out, "out")


def _table(sub: _Sub, ctx) -> _Sub:
    s, rows = sub.settings, sub.rows
    where = rows.col(s.get("rowsWhere")) if rows and s.get("rowsWhere") else None

    def gate(value, name="gated"):
        """``value`` on the rows of ``where``, else 0."""
        if where is None:
            return value
        node = sub.add(name, "if", f"{sub.label}: only the counted rows")
        sub.wire(where, (node, "condition"))
        sub.wire(value, (node, "then"))
        sub.wire((sub.number(0), "value"), (node, "else"))
        return (node, "out")

    lookup = s.get("lookup")
    units_where = where
    if lookup == "category":
        points = _category(sub, rows, gate)
    elif lookup == "attempt":
        field = rows.col(s.get("field")) if rows else None
        has = sub.add("has", "compare", "Has a try", op="gt")
        sub.wire(field, (has, "a"))
        sub.wire((sub.number(0), "value"), (has, "b"))
        counts = (has, "result")
        if where is not None:
            both = sub.add("counts", "and", "Counted rows with a try")
            sub.wire(where, (both, "inputs"))
            sub.wire(counts, (both, "inputs"))
            counts = (both, "result")
        one = sub.number(1)
        index = sub.add("index", "subtract", "Try minus 1")
        sub.wire(field, (index, "a"))
        sub.wire((one, "value"), (index, "b"))
        pick = sub.add("pick", "lookup", "Points by try", values=_values(s.get("table")))
        sub.wire((index, "out"), (pick, "index"))
        chosen = sub.add("gated", "if", "Points for rows with a try")
        sub.wire(counts, (chosen, "condition"))
        sub.wire((pick, "out"), (chosen, "then"))
        sub.wire((sub.number(0), "value"), (chosen, "else"))
        points = (chosen, "out")
        units_where = counts
    elif lookup == "quantity":
        points = _quantity(sub, rows, where)
    elif lookup == "perTile":
        points = _per_tile(sub, rows, gate)
    else:
        points = (sub.number(0), "value")
    out = sub.add("out", "sum", sub.label)
    sub.wire(points, (out, "in"))
    if lookup != "quantity":  # a quantity table makes its own units
        _units(sub, rows, units_where)
    return sub.finish(out, points=(out, "out"))


_MAX_BY = 10


def _category(sub: _Sub, rows, gate):
    s = sub.settings
    by = (
        [k for k in (s.get("by") or []) if isinstance(k, str)]
        if isinstance(s.get("by"), list)
        else []
    )
    options = [rows.options(k) if rows else [] for k in by]
    sizes = [max(len(o), 1) for o in options]
    combinations = 1
    for size in sizes:
        combinations *= size
        if combinations > MAX_ROWS:
            break
    if len(by) > _MAX_BY or len(set(by)) < len(by) or combinations > MAX_ROWS:
        # forged: too many combinations to build; the check reports the table as too big
        pick = sub.add("pick", "lookup", "Points by category", values=[0] * (MAX_ROWS + 1))
        sub.wire((sub.number(0), "value"), (pick, "index"))
        return gate((pick, "out"))
    terms = []
    for i, (key, keys) in enumerate(zip(by, options, strict=True)):
        stride = 1
        for size in sizes[i + 1 :]:
            stride *= size
        for k, option in enumerate(keys[1:], 1):
            weight = sub.number(k * stride)
            node = sub.add(f"index_{key}_{option}", "if", f"{key}: {option}")
            sub.wire(rows.col(key, option), (node, "condition"))
            sub.wire((weight, "value"), (node, "then"))
            sub.wire((sub.number(0), "value"), (node, "else"))
            terms.append((node, "out"))
    if not terms:
        index = (sub.number(0), "value")
    elif len(terms) == 1:
        index = terms[0]
    else:
        add = sub.add("index", "add", "Which row of the table")
        for term in terms:
            sub.wire(term, (add, "terms"))
        index = (add, "out")
    table = s.get("table") if isinstance(s.get("table"), dict) else {}
    values = [
        v if _is_int(v := table.get("|".join(combo), 0)) else 0
        for combo in itertools.product(*[o or [""] for o in options])
    ]
    pick = sub.add("pick", "lookup", "Points by category", values=values or [0])
    sub.wire(index, (pick, "index"))
    return gate((pick, "out"))


def _quantity(sub: _Sub, rows, where):
    s = sub.settings
    field = rows.col(s.get("field")) if rows else None
    cap_field = rows.col(s.get("capField")) if rows and s.get("capField") else None
    amount = field
    if cap_field:
        capped = sub.add("cap", "min", "Not more than allowed")
        sub.wire(field, (capped, "values"))
        sub.wire(cap_field, (capped, "values"))
        amount = (capped, "out")
    if where is not None:
        counted = sub.add("q", "if", "Quantity of the counted rows")
        sub.wire(where, (counted, "condition"))
        sub.wire(amount, (counted, "then"))
        sub.wire((sub.number(0), "value"), (counted, "else"))
        amount = (counted, "out")
    total_cap = s.get("totalCap")
    if _is_int(total_cap):
        limit = sub.number(total_cap, f"at most {total_cap} in all")
        earlier = sub.add("earlier", "running_sum", "Quantity of the rows before")
        sub.wire(amount, (earlier, "in"))
        with_this = sub.add("with_this", "add", "Including this row")
        sub.wire((earlier, "out"), (with_this, "terms"))
        sub.wire(amount, (with_this, "terms"))
        now = sub.add("total_now", "min", "Total so far, limited")
        sub.wire((with_this, "out"), (now, "values"))
        sub.wire((limit, "value"), (now, "values"))
        before = sub.add("total_before", "min", "Total before, limited")
        sub.wire((earlier, "out"), (before, "values"))
        sub.wire((limit, "value"), (before, "values"))
        given = sub.add("given", "subtract", "Counted in this row")
        sub.wire((now, "out"), (given, "a"))
        sub.wire((before, "out"), (given, "b"))
        amount = (given, "out")
    table = s.get("table") if isinstance(s.get("table"), dict) else {}
    pairs = []
    for key, pts in table.items():
        try:
            if int(key) <= MAX_QUANTITY:  # a forged key such as 10**6 would build a list that long
                pairs.append((int(key), pts if _is_int(pts) else 0))
        except TypeError, ValueError:
            continue
    pairs.sort()
    top = max([k for k, _ in pairs if k > 0], default=0)
    values = [0] + [next((p for k, p in reversed(pairs) if k <= q), 0) for q in range(1, top + 1)]
    pick = sub.add("pick", "lookup", "Points by quantity", values=values)
    sub.wire(amount, (pick, "index"))
    if "units" in sub.wanted:
        units = sub.add("units", "sum", f"{sub.label}: quantity counted")
        sub.wire(amount, (units, "in"))
        sub.outputs["units"] = (units, "out")
    return (pick, "out")


def _per_tile(sub: _Sub, rows, gate):
    s = sub.settings
    per_tile = sub.add("per_tile", "lookup", "Points per tile", values=_values(s.get("table")))
    tiles = sub.add("tiles", "max", "Tiles, not below 0")  # a map without a path has -1 tiles
    points = sub.add("points", "multiply", "Points of the stretch")
    sub.wire((per_tile, "out"), (points, "factors"))
    sub.wire((tiles, "out"), (points, "factors"))
    sub.wire((sub.number(0), "value"), (tiles, "values"))
    if rows:
        sub.wire(rows.col(s.get("attemptsField")), (per_tile, "index"))
        sub.wire(rows.col(s.get("tilesField")), (tiles, "values"))
    return gate((points, "out"))


_CONVERTERS = {
    "fixed": _fixed, "pointsPer": _points_per, "deduction": _deduction, "bonus": _bonus,
    "sum": _sum, "compare": _compare, "condition": _condition,
    "floor": _floor_or_ceiling("floor"), "ceiling": _floor_or_ceiling("ceiling"),
    "rounding": _rounding, "factorConst": _factor_const, "factorCount": _factor_count,
    "factorList": _factor_list, "multiply": _multiply, "rowCount": _row_count, "table": _table,
}  # fmt: skip


# Putting the links back ------------------------------------------------------------------------------


def _links(old_links: list[dict], subs: dict, ctx: _Context, extra: list[dict]) -> list[dict]:
    """The links of the converted graph; the nodes of the Lowest nodes made for link caps go to ``extra``."""
    out = [link for sub in subs.values() for link in sub.links]
    for link in old_links:
        source, target = _end(link, "from"), _end(link, "to")
        from_sub, to_sub = subs.get(_name(source.get("node"))), subs.get(_name(target.get("node")))
        if to_sub and target.get("port") in ("rows", "entries") and to_sub.rows:
            continue  # the sub-graph is wired to the columns of the list itself
        src = (source.get("node"), source.get("port"))
        if from_sub and _name(source.get("port")) in from_sub.outputs:
            src = from_sub.outputs[source["port"]]
        targets = [(target.get("node"), target.get("port"))]
        if to_sub and _name(target.get("port")) in to_sub.inputs:
            targets = to_sub.inputs[target["port"]]
        settings = link.get("settings") if isinstance(link.get("settings"), dict) else {}
        kept = {k: v for k, v in settings.items() if k != "cap"}
        if _is_int(settings.get("cap")):
            src = _cap(
                link, src, settings["cap"], ctx.by_id.get(_name(target.get("node"))), extra, out
            )
        for n, dst in enumerate(targets):
            new = {
                "id": link.get("id") if n == 0 else f"{link.get('id')}.{n + 1}",
                "type": _LINK_TYPE_OF_OLD.get(_name(link.get("type")), link.get("type")),
                "from": {"node": src[0], "port": src[1]},
                "to": {"node": dst[0], "port": dst[1]},
            }
            if kept:
                new["settings"] = copy.deepcopy(kept)
            out.append(new)
    return out


def _cap(link: dict, src: tuple, cap: int, target: dict | None, extra: list, out: list) -> tuple:
    """A Lowest node on the wire ``link`` (its source and the cap go in); returns what comes out."""
    base = f"{link.get('id')}.cap"
    limit = catalogue.new_node("number", f"{base}_limit", label=f"{cap}")
    limit["settings"]["value"] = str(cap)
    lowest = catalogue.new_node("min", base, label=f"At most {cap}")
    pos = (target or {}).get("pos")
    if isinstance(pos, dict) and all(_is_number(pos.get(k)) for k in ("x", "y")):
        lowest["pos"] = {"x": pos["x"] - _STEP_X // 2, "y": pos["y"] - _STEP_Y}
        limit["pos"] = {"x": pos["x"] - _STEP_X, "y": pos["y"] - _STEP_Y}
    extra += [limit, lowest]
    out.append(
        {
            "id": f"{base}.1",
            "type": "number",
            "from": {"node": limit["id"], "port": "value"},
            "to": {"node": base, "port": "values"},
        }
    )
    out.append(
        {
            "id": f"{base}.2",
            "type": "number",
            "from": {"node": src[0], "port": src[1]},
            "to": {"node": base, "port": "values"},
        }
    )
    return (base, "out")


def _retype(graph: dict) -> None:
    """Each link has the type of the port it comes from (an old ``points`` or ``count`` is a number)."""
    by_id = {n["id"]: n for n in graph["nodes"] if isinstance(n.get("id"), str)}
    for link in graph["links"]:
        source = by_id.get(_name(_end(link, "from").get("node")))
        port = catalogue.port_of(source, _end(link, "from").get("port")) if source else None
        if port:
            link["type"] = port.type


def _round_before_final(graph: dict) -> None:
    from rescue.rules.graph.check import check

    for problem in check(graph):
        if problem.code != "fraction-at-final":
            continue
        for link_id in problem.links:
            link = next((link for link in graph["links"] if link.get("id") == link_id), None)
            if link is None:
                continue
            node_id = f"{link_id}.round"
            rounding = catalogue.new_node("round", node_id, label="Whole points")
            final = next(n for n in graph["nodes"] if n.get("id") == link["to"]["node"])
            pos = final.get("pos")
            if isinstance(pos, dict) and all(_is_number(pos.get(k)) for k in ("x", "y")):
                rounding["pos"] = {
                    "x": pos["x"] - 140,
                    "y": pos["y"] + 90,
                }
            graph["nodes"].append(rounding)
            graph["links"].append(
                {
                    "id": f"{link_id}.out",
                    "type": "number",
                    "from": {"node": node_id, "port": "out"},
                    "to": link["to"],
                }
            )
            link["to"] = {"node": node_id, "port": "in"}
