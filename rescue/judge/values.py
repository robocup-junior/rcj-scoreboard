"""From what a judge entered (judge log v2) to the run values of a rule graph.

Driven by how the graph's inputs are entered (:func:`rescue.rules.layout.model.inputs_of`) and the
element types the map embeds (a type's ``link`` names the input it feeds and the values it fixes;
:class:`rescue.judge.rows.Placed`). Per input kind:

* **ticks** (entered on the map): one ``{"done"}`` row per placement that feeds the input, in
  path (Line) or tile order (Maze), a weighted input (obstacle, ...) repeated per copy; the entry is
  ``{row id: done}``.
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
or one outside its limits raises :class:`InvalidJudgeLog`.
"""

from __future__ import annotations

from core.rule_graph.catalogue import list_fields
from rescue.judge.log import InvalidJudgeLog, bounds, field_bounds, number
from rescue.judge.rows import Placed, line_stretches
from rescue.maps import model as map_model
from rescue.rules.layout.model import inputs_of


def _container(value, kind):
    if value is None:
        return kind()
    if not isinstance(value, kind):
        raise InvalidJudgeLog
    return value


class _Reader:
    """One pass over the entries of one run."""

    def __init__(self, graph, definition, inputs, entry):
        self.definition = definition or {}
        self.specs = inputs_of(graph)
        self.nodes = {n["id"]: n for n in graph["nodes"] if n.get("id") in self.specs}
        self.inputs = inputs
        self.entry = entry
        self.placed = Placed(graph.get("league", ""), self.definition, self.specs, entry=entry)
        self._stretches = None
        self.lops: dict[str, int] = {}  # row id -> lack of progress, for the derived counts

    @property
    def stretches(self):
        if self._stretches is None:
            self._stretches = line_stretches(self.definition, entry=self.entry)
        return self._stretches

    # ticks -----------------------------------------------------------------------------------

    def ticks(self, node_id):
        given, known, rows = _container(self.inputs.get(node_id), dict), set(), []
        for element in self.placed.of_input(node_id):
            known.add(element["id"])
            done = _bool(given.get(element["id"], False))
            rows += [{"done": done} for _ in range(element["weight"])]
        if not given.keys() <= known:
            raise InvalidJudgeLog
        return rows

    # lists -----------------------------------------------------------------------------------

    def list_rows(self, node):
        raw, entry = self.inputs.get(node["id"]), self.specs[node["id"]]
        fields = {f["key"]: f for f in list_fields(node)}
        sides = {k: v for k, v in entry["fields"].items() if k in fields}
        source = entry["rows"]
        if source == "added":
            return self._added(entry, _container(raw, list), fields)
        given = _container(raw, dict)
        out, known = [], set()
        for row in self._base_rows(node["id"], source):
            known.add(row["id"])
            judged = _container(given.get(row["id"]), dict)
            if not judged.keys() <= fields.keys():
                raise InvalidJudgeLog
            out.append(self._row(row, judged, fields, sides))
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

    def _row(self, row, judged, fields, sides):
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
                out[key] = self._judged(fields[key], judged.get(key))
        return out

    def _added(self, entry, given, fields):
        rows = []
        for raw in given:
            if not isinstance(raw, dict) or not raw.keys() <= fields.keys():
                raise InvalidJudgeLog
            rows.append({k: self._judged(fields[k], v) for k, v in raw.items()})
        for key, options in (entry.get("limit") or {}).items():
            for option in options:
                taken = sum(1 for r in rows if r.get(key) == option)
                if taken > map_model.victim_counts(self.definition)[option]:
                    raise InvalidJudgeLog
        return rows

    def _judged(self, field, value):
        """One value the judge entered for ``field`` (``None``: nothing entered yet), checked."""
        kind = field["kind"]
        if kind == "tick":
            return False if value is None else _bool(value)
        if kind == "choice":
            if value is not None and value not in [o["key"] for o in field.get("options") or ()]:
                raise InvalidJudgeLog
            return value
        return 0 if value is None else number(value, *field_bounds(field))

    # derived counts --------------------------------------------------------------------------

    def derived(self, which):
        if which == "lops_total":
            return sum(self.lops.values())
        if which == "lops_evac":
            ordered = [self.lops.get(r["id"], 0) for r in self.stretches]
            index = map_model.evacuation_lop_index(self.definition)
            zoned = map_model.has_zone(self.definition)
            return ordered[index] if zoned and 0 <= index < len(ordered) else 0
        return map_model.victim_counts(self.definition)["live"]  # live_victims

    # one number ------------------------------------------------------------------------------

    def count(self, node):
        raw = self.inputs.get(node["id"])
        return 0 if raw is None else number(raw, *bounds(node))


def _bool(value) -> bool:
    if not isinstance(value, bool):
        raise InvalidJudgeLog
    return value


def row_ids(graph: dict, definition: dict | None, *, entry: bool = False) -> dict:
    """``{list input id: [row id, ...]}`` of the list inputs read from the map (stretches, element
    rows), in the order :func:`build_values` gives their rows."""
    reader = _Reader(graph, definition, {}, entry)
    return {
        node_id: [row["id"] for row in reader._base_rows(node_id, spec["rows"])]
        for node_id, spec in reader.specs.items()
        if spec.get("rows", "added") != "added"
    }


def build_values(
    graph: dict,
    definition: dict | None,
    inputs: dict,
    *,
    clock: int | None = None,
    entry: bool = False,
) -> dict:
    """``{input node id: run value}`` for ``graph`` from the judge's ``inputs`` (log v2) on the
    normalized map ``definition`` (None: a league without a map) and the ``clock`` seconds.
    ``entry``: Line Entry (one ramp per run of ramp tiles). Raises :class:`InvalidJudgeLog`."""
    reader = _Reader(graph, definition, inputs, entry)
    if not isinstance(inputs, dict) or not inputs.keys() <= reader.specs.keys():
        raise InvalidJudgeLog
    values, derived = {}, {}
    for node_id, node in reader.nodes.items():
        spec = reader.specs[node_id]
        enter = spec.get("enter")
        if node_id in inputs and enter in ("clock", "derived"):
            raise InvalidJudgeLog  # nobody enters these
        match node["type"]:
            case "ticks":
                values[node_id] = reader.ticks(node_id)
            case "tick":
                values[node_id] = _bool(inputs.get(node_id, False))
            case "list":
                values[node_id] = reader.list_rows(node)
            case "time":
                if clock is not None:
                    values[node_id] = number(clock, *bounds(node))
            case _ if enter == "derived":
                derived[node_id] = spec["derived"]
            case _:
                values[node_id] = reader.count(node)
    for node_id, which in derived.items():  # after the lists they are summed from
        values[node_id] = reader.derived(which)
    return values
