"""From what a judge entered (judge log v2) to the run values of a rule graph.

Driven by the layout (``layout["inputs"][node id]`` says how each graph input is filled) and the
element types the map embeds (a type's ``link`` names the input it feeds and the values it fixes;
:class:`rescue.judge.rows.Placed`). Per input kind:

* **ticks** (entered on the map): one ``{"done"}`` row per placement that feeds the input, in
  path (Line) or tile order (Maze), a weighted input (obstacle, ...) repeated per copy; the entry is
  ``{row id: done}``. Entered in the panel: a list of done flags.
* **tick**, **count**, **capped**: the entered value (a flow tick is entered like a panel one: the
  Start page's Advance writes it). A derived count (``lops_total``, ``lops_evac``, ``live_victims``)
  comes from the other entries and the map. **time**: the clock's seconds.
* **list**: rows by the entry's row source, ``stretches`` (``cp:N``) and ``last_stretch`` (``last``)
  from :func:`rescue.judge.rows.line_stretches`, ``element`` one row per placement that feeds the
  input (Maze victims, blue tiles, the organizer's own types), ``added`` the entered list. A field is
  ``map`` (from the map: the type's link values, the placement's attributes or rings, the tiles of a
  stretch), ``map-computed`` (the walls' linear / floating) or ``judge`` / ``judge-on-map`` (entered,
  by row id).

Every entry is checked while it is read: an unknown input, element or row id, a wrong kind of value
or one outside its limits raises :class:`InvalidJudgeLog`. The controls' rules apply to the judge's
numbers on the way (:mod:`rescue.judge.controls`).
"""

from __future__ import annotations

from core.rule_graph.catalogue import list_fields
from rescue.judge.log import InvalidJudgeLog, bounds, field_bounds, number
from rescue.judge.rows import Placed, line_stretches
from rescue.maps import model as map_model
from rescue.rules.layout.starter import INPUT_TYPES

ControlKey = tuple[str, str | None, str | None]


def _derive_controls(layout: dict, values: dict) -> dict[ControlKey, dict]:
    """The effects of control ``values`` by entry: ``{"add": total}`` and optional ``"set"``."""
    controls = layout.get("controls") or {}
    if not values.keys() <= controls.keys():
        raise InvalidJudgeLog
    effects: dict[ControlKey, dict] = {}
    for control_id, control in controls.items():
        for row, value in (values.get(control_id) or {}).items():
            if value is None:
                continue
            fills = control.get("fills")
            if fills:
                effects.setdefault((fills["input"], row, fills["field"]), {"add": 0})["set"] = value
            for rule in control.get("when") or []:
                if rule.get("is") != value:
                    continue
                for action in rule.get("do") or []:
                    if action.get("op") not in ("add", "set"):
                        continue
                    field = action.get("field")
                    slot = effects.setdefault(
                        (action["input"], row if field else None, field), {"add": 0}
                    )
                    if action["op"] == "add":
                        slot["add"] += action["n"]
                    else:
                        slot["set"] = action["value"]
    return effects


def _resolve_control(
    effects: dict[ControlKey, dict], key: ControlKey, entered, low=None, high=None
):
    slot = effects.get(key)
    if slot is None:
        return entered
    value = slot["set"] if "set" in slot else entered + slot["add"]
    if isinstance(value, bool):
        return value
    if low is not None:
        value = max(value, low)
    return min(value, high) if high is not None else value


#: What a layout's ``limit`` names (``map.<count>``) in the map's ``victims``.
MAP_COUNTS = {"map.live_victims": "live", "map.dead_victims": "dead"}


def _container(value, kind):
    if value is None:
        return kind()
    if not isinstance(value, kind):
        raise InvalidJudgeLog
    return value


class _Reader:
    """One pass over the entries of one run."""

    def __init__(self, layout, graph, definition, inputs, controls, entry):
        self.layout, self.definition = layout, definition or {}
        self.nodes = {n["id"]: n for n in graph["nodes"] if n.get("type") in INPUT_TYPES}
        self.inputs = inputs
        self.effects = _derive_controls(layout, controls or {})
        self.entry = entry
        self.placed = Placed(
            graph.get("league", ""), self.definition, layout.get("inputs") or {}, entry=entry
        )
        self._stretches = None
        self.lops: dict[str, int] = {}  # row id -> lack of progress, for the derived counts

    @property
    def stretches(self):
        if self._stretches is None:
            self._stretches = line_stretches(self.definition, entry=self.entry)
        return self._stretches

    # ticks -----------------------------------------------------------------------------------

    def ticks(self, node_id, entry):
        raw = self.inputs.get(node_id)
        if entry.get("enter") != "map":
            return [{"done": _bool(done)} for done in _container(raw, list)]
        given, known, rows = _container(raw, dict), set(), []
        for element in self.placed.of_input(node_id):
            known.add(element["id"])
            done = _bool(given.get(element["id"], False))
            rows += [{"done": done} for _ in range(element["weight"])]
        if not given.keys() <= known:
            raise InvalidJudgeLog
        return rows

    # lists -----------------------------------------------------------------------------------

    def list_rows(self, node, entry):
        raw = self.inputs.get(node["id"])
        fields = {f["key"]: f for f in list_fields(node)}
        sides = {k: v for k, v in (entry.get("fields") or {}).items() if k in fields}
        source = entry["rows"]
        if source == "added":
            return self._added(node["id"], entry, _container(raw, list), fields, sides)
        given = _container(raw, dict)
        out, known = [], set()
        for row in self._base_rows(node["id"], source):
            known.add(row["id"])
            judged = _container(given.get(row["id"]), dict)
            if not judged.keys() <= fields.keys():
                raise InvalidJudgeLog
            out.append(self._row(node["id"], row, judged, fields, sides))
            if source != "element" and "lop" in out[-1]:
                self.lops[row["id"]] = out[-1]["lop"]
        if not given.keys() <= known:
            raise InvalidJudgeLog
        return out

    def _base_rows(self, node_id, source):
        if source in ("stretches", "last_stretch"):
            last = source == "last_stretch"
            return [
                {**r, "tile": None, "values": {}, "facts": {"tiles": r["tiles"]}}
                for r in self.stretches
                if (r["id"] == "last") == last
            ]
        return self.placed.of_input(node_id)

    def _row(self, node_id, row, judged, fields, sides):
        out = {}
        for key, side in sides.items():
            if side in ("map", "map-computed"):
                if key in row["values"]:
                    out[key] = row["values"][key]
                elif key in row["facts"]:
                    out[key] = row["facts"][key]
                elif side == "map-computed" and row["tile"] is not None:
                    computed = self.placed.computed(key, row["tile"])
                    if computed is not None:
                        out[key] = computed
            else:
                out[key] = self._judged(node_id, row["id"], key, fields[key], judged.get(key))
        return out

    def _added(self, node_id, entry, given, fields, sides):
        rows = []
        for raw in given:
            if not isinstance(raw, dict) or not raw.keys() <= sides.keys():
                raise InvalidJudgeLog
            rows.append({k: self._judged(node_id, None, k, fields[k], v) for k, v in raw.items()})
        for key, options in (entry.get("limit") or {}).items():
            for option, counted in options.items():
                taken = sum(1 for r in rows if r.get(key) == option)
                if taken > map_count(self.definition, counted):
                    raise InvalidJudgeLog
        return rows

    def _judged(self, node_id, row_id, key, field, value):
        """One value the judge entered for ``field`` (``None``: nothing entered yet), checked and
        after the controls' rules."""
        kind = field["kind"]
        if kind == "tick":
            entered = False if value is None else _bool(value)
            return _resolve_control(self.effects, (node_id, row_id, key), entered)
        if kind == "choice":
            if value is not None and value not in [o["key"] for o in field.get("options") or ()]:
                raise InvalidJudgeLog
            return value
        low, high = field_bounds(field)
        entered = 0 if value is None else number(value, low, high)
        return _resolve_control(self.effects, (node_id, row_id, key), entered, low, high)

    # derived counts --------------------------------------------------------------------------

    def derived(self, which):
        if which == "lops_total":
            return sum(self.lops.values())
        if which == "lops_evac":
            ordered = [self.lops.get(r["id"], 0) for r in self.stretches]
            index = map_model.evacuation_lop_index(self.definition)
            zoned = map_model.has_zone(self.definition)
            return ordered[index] if zoned and 0 <= index < len(ordered) else 0
        return map_count(self.definition, "map.live_victims")  # live_victims

    # one number ------------------------------------------------------------------------------

    def count(self, node_id, node):
        low, high = bounds(node)
        raw = self.inputs.get(node_id)
        entered = 0 if raw is None else number(raw, low, high)
        return _resolve_control(self.effects, (node_id, None, None), entered, low, high)


def _bool(value) -> bool:
    if not isinstance(value, bool):
        raise InvalidJudgeLog
    return value


def map_count(definition, name) -> int:
    """The map's count behind a layout's ``map.<name>`` (live or dead victims of a Line map)."""
    return map_model.victim_counts(definition)[MAP_COUNTS[name]]


def row_ids(layout: dict, graph: dict, definition: dict | None, *, entry: bool = False) -> dict:
    """``{list input id: [row id, ...]}`` of the list inputs read from the map (stretches, element
    rows), in the order :func:`build_values` gives their rows."""
    reader = _Reader(layout, graph, definition, {}, None, entry)
    out = {}
    for node_id, node in reader.nodes.items():
        spec = (layout.get("inputs") or {}).get(node_id) or {}
        if node["type"] == "list" and spec.get("rows") not in (None, "added"):
            out[node_id] = [row["id"] for row in reader._base_rows(node_id, spec["rows"])]
    return out


def build_values(
    layout: dict,
    graph: dict,
    definition: dict | None,
    inputs: dict,
    *,
    clock: int | None = None,
    controls: dict | None = None,
    entry: bool = False,
) -> dict:
    """``{input node id: run value}`` for ``graph`` from the judge's ``inputs`` (log v2) on the
    normalized map ``definition`` (None: a league without a map), the ``clock`` seconds and the
    ``controls`` values. ``entry``: Line Entry (one ramp per run of ramp tiles). Inputs the layout
    has no entry for get no value (the graph scores them as nothing entered). Raises
    :class:`InvalidJudgeLog`."""
    reader = _Reader(layout, graph, definition, inputs, controls, entry)
    entries = layout.get("inputs") or {}
    if not isinstance(inputs, dict) or not inputs.keys() <= entries.keys() & reader.nodes.keys():
        raise InvalidJudgeLog
    values, derived = {}, {}
    for node_id, node in reader.nodes.items():
        spec = entries.get(node_id)
        if spec is None:
            continue
        enter = spec.get("enter")
        if node_id in inputs and (enter in ("clock", "derived")):
            raise InvalidJudgeLog  # nobody enters these
        match node["type"]:
            case "ticks":
                values[node_id] = reader.ticks(node_id, spec)
            case "tick" if enter == "map":
                values[node_id] = any(r["done"] for r in reader.ticks(node_id, spec))
            case "tick":
                values[node_id] = _bool(inputs.get(node_id, False))
            case "list":
                values[node_id] = reader.list_rows(node, spec)
            case "time":
                if clock is not None:
                    values[node_id] = number(clock, *bounds(node))
            case _ if enter == "derived":
                derived[node_id] = spec["derived"]
            case _:
                values[node_id] = reader.count(node_id, node)
    for node_id, which in derived.items():  # after the lists they are summed from
        values[node_id] = reader.derived(which)
    return values
