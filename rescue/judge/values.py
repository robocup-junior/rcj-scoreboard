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
from core.rule_graph.nodes import VOID
from rescue.elements.schema import effect
from rescue.judge import controls as controls_module
from rescue.judge.log import InvalidJudgeLog, bounds, field_bounds, number
from rescue.judge.rows import Placed, line_stretches, maze_victims
from rescue.maps import model as map_model
from rescue.rules.layout.model import CHECKPOINT, FINISHED
from rescue.rules.layout.starter import INPUT_TYPES

#: The bind of the tick that says the robot finished (and left the evacuation zone).
EXIT_BIND = "line.exit"

#: What a layout's ``limit`` names (``map.<count>``) in the map's ``victims``.
MAP_COUNTS = {"map.live_victims": "live", "map.dead_victims": "dead"}


def exit_ticks(nodes: dict, types: dict) -> set[str]:
    """The tick inputs that say the robot finished (and left the evacuation zone): the one bound
    as the exit, and any that an element type with the zone exit effect links."""
    linked = {(t.get("link") or {}).get("input") for t in types.values() if effect(t, "zone_exit")}
    return {
        i
        for i, n in nodes.items()
        if n["type"] == "tick" and (n.get("binds") == EXIT_BIND or i in linked)
    }


def _container(value, kind):
    if value is None:
        return kind()
    if not isinstance(value, kind):
        raise InvalidJudgeLog
    return value


class _Reader:
    """One pass over the entries of one run."""

    def __init__(
        self,
        layout,
        graph,
        definition,
        inputs,
        controls,
        entry,
        clock=None,
        round_name="",
        all_reached=False,
    ):
        """``controls``: the answers (None: no entry is read, only the rows); ``clock``: ``(seconds,
        Time input id or None, running)`` for the facts the score rules read."""
        self.layout, self.definition, self.graph = layout, definition or {}, graph
        self.nodes = {n["id"]: n for n in graph["nodes"] if n.get("type") in INPUT_TYPES}
        self.inputs = inputs
        self.controls = controls or {}
        self.all_reached = all_reached
        self.entry = entry
        self.placed = Placed(
            graph.get("league", ""), self.definition, layout.get("inputs") or {}, entry=entry
        )
        self.round_name = round_name
        self._stretches = None
        self.lops: dict[str, int] = {}  # row id -> lack of progress, for the derived counts
        self.effects = (
            {}
            if controls is None
            else controls_module.derive(layout, self.controls, self._context(clock))
        )

    @property
    def stretches(self):
        if self._stretches is None:
            self._stretches = line_stretches(self.definition, entry=self.entry)
        return self._stretches

    def _context(self, clock) -> controls_module.FlowContext | None:
        """The facts the layout's score rules read (None: it has none)."""
        if not self.layout.get("score_rules"):
            return None
        seconds, clock_input, running = clock or (None, None, False)
        from rescue.rules.service import clock_node, limit_of  # service imports this module

        limit = limit_of(clock_node(self.graph, clock_input))  # what the judge page's clock shows
        context = controls_module.FlowContext(
            clock_running=running,
            time_left=controls_module.time_left(limit, seconds),
            round=controls_module.round_number(self.round_name),
        )
        doc = self.definition
        if self.graph.get("league") == "line" and doc:
            zone = map_model.evacuation_lop_index(doc) if map_model.has_zone(doc) else None
            context.rounds = tuple(
                controls_module.Round(r["id"], i == zone) for i, r in enumerate(self.stretches)
            )
            context.victims = sum(map_model.victim_counts(doc).values())
        elif self.graph.get("league") == "maze" and doc:
            context.victims = len(maze_victims(doc))
            context.tiles = self._tile_facts()
        context.entered = self._entered_tiles()
        return context

    def _tile_facts(self) -> dict[str, dict[str, str]]:
        """Kind (black: a type the robot may not enter; blue) and linear / floating of every tile."""
        types, kinds = self.placed.types, {}
        for element in self.definition["elements"]:
            kind = types[element["type"]]
            tile = map_model.tile_key(element["tile"])
            if effect(kind, "no_entry"):
                kinds[tile] = "black"
            elif (
                element["type"] == "blue"
            ):  # shortcut: the bundled Blue tile type's id, not its link
                kinds.setdefault(tile, "blue")
        return {
            tile: {"kind": kinds.get(tile, "normal"), "linear": self.placed.tile_kind(tile)}
            for tile in map(map_model.tile_key, map_model.maze_tiles(self.definition))
        }

    def _entered_tiles(self) -> tuple[str, ...]:
        """The tiles the judge entered rows for: the rows of the map-read inputs in the log that
        hold something (a tick or a number taken back is nothing entered)."""
        tiles = {}
        for node_id, raw in self.inputs.items():
            if isinstance(raw, dict):
                rows = {r["id"]: r["tile"] for r in self.placed.of_input(node_id) if r["tile"]}
                tiles.update({rows[i]: None for i, v in raw.items() if i in rows and entered(v)})
        return tuple(tiles)

    def finished(self) -> bool:
        """An exit tick is set: the last stretch was reached."""
        for node_id in exit_ticks(self.nodes, self.placed.types):
            if spec := (self.layout.get("inputs") or {}).get(node_id):
                if spec.get("enter") == "map":
                    if any(row["done"] for row in self.ticks(node_id, spec)):
                        return True
                elif self.inputs.get(node_id) is True:
                    return True
        return False

    def reached(self, row_id: str, out: dict) -> bool:
        """The judge said the robot reached the end of this stretch."""
        if self.all_reached:
            return True
        if row_id == "last":
            if self.finished():
                return True
            # a map with an evacuation zone has its exit tick; only one without is asked
            if self.definition and map_model.has_zone(self.definition):
                return False
            return (self.controls.get(FINISHED) or {}).get("last") is True
        answer = (self.controls.get(CHECKPOINT) or {}).get(row_id)
        return answer is True or out.get("reached") is True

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
        if source == "element":
            known |= self.placed.unscored(node["id"])
        for row in self._base_rows(node["id"], source):
            known.add(row["id"])
            judged = _container(given.get(row["id"]), dict)
            if not judged.keys() <= fields.keys():
                raise InvalidJudgeLog
            out.append(self._row(node["id"], row, judged, fields, sides))
            if (
                source != "element"
                and "tiles" in out[-1]
                and not (out[-1]["tiles"] and self.reached(row["id"], out[-1]))
            ):
                out[-1].update(tiles=0, **{VOID: ("tiles",)})  # also below the field's Lowest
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
                value = judged.get(key)
                out[key] = self._judged(node_id, row["id"], key, fields[key], value, row["tile"])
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

    def _judged(self, node_id, row_id, key, field, value, tile=None):
        """One value the judge entered for ``field`` (``None``: nothing entered yet), checked and
        after the controls' rules (``tile``: the tile the row is on, for the tile-scoped ones)."""
        kind = field["kind"]
        if kind == "tick":
            entered = False if value is None else _bool(value)
            return controls_module.resolve(self.effects, (node_id, row_id, key), entered, tile=tile)
        if kind == "choice":
            if value is not None and value not in [o["key"] for o in field.get("options") or ()]:
                raise InvalidJudgeLog
            return value
        low, high = field_bounds(field)
        entered = 0 if value is None else number(value, low, high)
        at = (node_id, row_id, key)
        return controls_module.resolve(self.effects, at, entered, low, high, tile=tile)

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
        return controls_module.resolve(self.effects, (node_id, None, None), entered, low, high)


def entered(value) -> bool:
    """Whether an entry of the log holds anything."""
    if isinstance(value, dict):
        return any(map(entered, value.values()))
    if isinstance(value, list):
        return any(map(entered, value))
    return value not in (None, False, 0, "")


def _bool(value) -> bool:
    if not isinstance(value, bool):
        raise InvalidJudgeLog
    return value


def map_count(definition, name) -> int:
    """The map's count behind a layout's ``map.<name>`` (live or dead victims of a Line map)."""
    return map_model.victim_counts(definition)[MAP_COUNTS[name]]


def fitting(layout, graph, definition, inputs: dict, *, entry: bool = False) -> tuple[dict, list]:
    """``(kept, gone)``: ``inputs`` without what ``graph``, ``layout`` and the map no longer have
    (staff changed the map or the rule set of a run being judged), and the names of the inputs
    that lost something the judge had entered."""

    def fits(part) -> bool:
        try:
            build_values(layout, graph, definition, part, entry=entry)
        except InvalidJudgeLog:
            return False
        return True

    if fits(inputs):
        return inputs, []
    kept = {}
    for node_id, raw in inputs.items():
        if fits({node_id: raw}):
            kept[node_id] = raw
        elif isinstance(raw, dict):
            rows = {}
            for row_id, row in raw.items():
                if isinstance(row, dict):
                    row = {k: v for k, v in row.items() if fits({node_id: {row_id: {k: v}}})}
                if row != {} and fits({node_id: {row_id: row}}):
                    rows[row_id] = row
            if rows:
                kept[node_id] = rows
        elif isinstance(raw, list):
            rows = []
            for row in raw:
                if fits({node_id: [*rows, row]}):
                    rows.append(row)
            if rows:
                kept[node_id] = rows
    labels = {n["id"]: n.get("label") or n["id"] for n in graph["nodes"]}
    gone = [labels.get(i, i) for i, raw in inputs.items() if kept.get(i) != raw and entered(raw)]
    return kept, gone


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
    clock_input: str | None = None,
    controls: dict | None = None,
    clock_running: bool = False,
    round_name: str = "",
    entry: bool = False,
    all_reached: bool = False,
) -> dict:
    """``{input node id: run value}`` for ``graph`` from the judge's ``inputs`` (log v2) on the
    normalized map ``definition`` (None: a league without a map), the ``clock`` seconds and the
    ``controls`` values (``clock_running`` and ``round_name`` (the run's round): facts for the score rules; the clock fills the Time input ``clock_input``, or every Time input the layout
    has the clock enter when None). ``entry``: Line Entry (one ramp per run of ramp tiles). Inputs the layout
    has no entry for get no value (the graph scores them as nothing entered). A Line stretch counts
    its tiles only when its checkpoint was answered Yes (the last one: when an exit is ticked, or
    on a map without an evacuation zone when *Reached the end* was answered Yes);
    ``all_reached`` counts every stretch (the map's maximum). Raises
    :class:`InvalidJudgeLog`."""
    reader = _Reader(
        layout,
        graph,
        definition,
        inputs,
        controls or {},
        entry,
        (clock, clock_input, clock_running),
        round_name,
        all_reached,
    )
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
                if clock is not None and clock_input in (None, node_id):
                    values[node_id] = number(clock, *bounds(node))
            case _ if enter == "derived":
                derived[node_id] = spec["derived"]
            case _:
                values[node_id] = reader.count(node_id, node)
    for node_id, which in derived.items():  # after the lists they are summed from
        values[node_id] = reader.derived(which)
    return values
