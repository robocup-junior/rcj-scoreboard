# Rule graph format, version 2

Version 2 removed the map-item concept: type `ticks` became `ticks`; `mapItem`, a list's `rows` source and a list field's `by` are gone. A reader still accepts version 1 and upgrades it in memory (the content hash is of the upgraded form); it refuses a higher version.

A rule set as a graph: **input nodes** (what the judge records), **calculation nodes**, and exactly one **Final score** node, joined by **typed links**. Everything is plain JSON with integers only (factors are thousandths, like schema 1). The code is in `rescue/rules/graph/`: `model.py` (reading), `catalogue.py` (node types, ports, wiring rules), `check.py`, `evaluate.py` and `nodes.py` (evaluation), `dryrun.py`.

```jsonc
{
  "format": "rcj-rule-graph",   // fixed
  "version": 2,                 // bump on any change a v2 reader cannot ignore
  "name": "Rescue Line 2026",
  "league": "line",
  "source": { "ruleSet": "Rescue Line 2026" },   // free provenance, not read by the evaluator
  "nodes": [ /* Node */ ],
  "links": [ /* Link */ ]
}
```

## Node

```jsonc
{ "id": "t_stretch",            // unique within the graph, never shown
  "type": "table",              // one of the types below
  "label": "Tiles between checkpoints",   // the name users see
  "settings": { ... },          // per type, see below
  "binds": "line.stretches",    // input nodes only: which judge-payload field fills it ("" when none)
  "pos": { "x": 100, "y": 240 } // editor layout only
}
```

There is no `screen` block: the graph holds rule data only (kind, name and limits of each input), not how the judge screen shows it. `binds` names the adapter value that fills an input (see Binds); it is never shown or edited. It survives copy and edit while the node type still fits the field; otherwise it is cleared and the check notes it (`bind-cleared`).

## Link

```jsonc
{ "id": "l12", "type": "points",
  "from": { "node": "pp_gap", "port": "points" },
  "to":   { "node": "sum_el",  "port": "terms" },
  "settings": { "label": "…", "cap": 8 } }   // both optional; cap only on points and count links
```

`type` is redundant (it is the type of the two ports) and is stored so a reader can check without the catalogue. Links are listed in creation order; that order matters only for **Multiply** (factors are applied one after the other).

### Link types (a link joins ports of the same type only)

| type | carries | colour |
|---|---|---|
| `points` | a number of points, or an exact fraction | orange |
| `count` | a whole number | blue |
| `yesno` | true / false | green |
| `factor` | a multiplier (number or exact fraction) | purple |
| `list` | rows of a list input | ochre |
| `time` | seconds | grey |

## Ports and cardinality

A port is `{ id, dir: in|out, type, min, max }`. The editor shows `min..max` next to each input (outputs may fan out to any number of inputs: `0..∞`). Ports can depend on a setting (`carries`, `lessMilli`, `deadAfterLive`); changing the setting re-types the ports and links that no longer fit are flagged by the check, not silently deleted.

## Graph check (`GraphEngine.check`)

Errors: not exactly one `final`; a link whose port is missing or runs the wrong way; **type mismatch**; an input port below `min` (required but unwired) or above `max`; **a cycle**; a calculation node that does not lead to the Final score (dangling); a setting that names a list field that is not there or is the wrong kind; an empty table; a missing floor/ceiling number. Warnings: an input node nothing scores. Each problem carries the node ids, link ids and (where it belongs to one field of a node's pop-up) the field key, so the pop-up shows it under that field.
Wiring is refused up front by the same rules (`canConnect`): wrong direction, type, port full, duplicate, self, or a loop.

## Evaluation

Topological order from the wiring (Kahn); a node runs when everything wired into it has run. A link value passes through the link's `cap`. The result is `final.score`, `final.raw` (the optional raw input, else the score) and `final.time`. Points and factors keep exact fractions where the engine does (`{n, d}` in a breakdown). Nothing uses floating point: points and factors are exact `Fraction`s. Rounding is half up, `floor(x + 1/2)`, toward +∞ (−2.5 → −2, 2.5 → 3).

A **run** (not part of the graph) is `{ [inputNodeId]: value }`:
tick → boolean · ticks → `[{done, n}]` (n = the weight of the tick) · count / capped / time → number · list → array of row objects keyed by field key.

## Node types

Settings are the whole `settings` object; every key has a default (`GraphEngine.NODES[type].defaults()`).

### Input nodes (output only)

| type | ports out | settings | judge screen shows |
|---|---|---|---|
| `tick` | `value` yesno | – | a yes/no |
| `ticks` | `ticked` count | `countAs`: `one` \| `number` (the weight `n` of each tick), `perRun` (bool: count a row of consecutive ramp tiles once; Line Entry) | a list of done / not done ticks, each with an optional weight; gives how many were ticked, or their weights added |
| `count` | `count` count | `min`, `max` (null = open) | a stepper |
| `capped` | `count` count | `max` (≥ 1) | a 0..N picker |
| `list` | `rows` list | `fields: [{key, label, kind: tick\|count\|capped\|number\|choice, options?: [{key,label}], max?: n \| {field}, min?}]` | a table of rows with those fields |
| `time` | `time` time | `limit` (seconds, null = none) | a mm:ss field |

Every input also has a `label` and `binds`.

### Calculation nodes

| type | ports in | ports out | settings | meaning |
|---|---|---|---|---|
| `fixed` | – | `points` | `points` | a constant |
| `pointsPer` | `count` count 1..1 | `points` | `points` | points each × count (negative takes off) |
| `deduction` | `count` count 1..1 | `points` | `pointsOff` | −`pointsOff` × count |
| `bonus` | `terms` points 0..∞ | `points` | `constant` | constant + everything wired in |
| `sum` | `terms` *carries* 1..∞ | `out` | `carries`: points \| count | adds |
| `rowCount` | `rows` list 1..1 | `count` | `mode`: ticked \| first \| sum, `field` | rows ticked / rows whose field = 1 / sum of the field |
| `table` | `rows` list 1..1 | `points`, `units` count | `lookup`: category \| attempt \| quantity \| perTile, `rowsWhere` (tick field or ""), then per lookup: `by[]` + `table{"a\|b": pts}`; `field` + `table[]`; `field`, `capField`, `totalCap`, `table{qty: pts}`; `tilesField`, `attemptsField`, `table[]` | points looked up per row; `units` = rows counted (quantity: the quantity) |
| `compare` | `value` *carries* 1..1 | `result` yesno | `carries`, `op`: gt \| gte \| lt, `limit` | number test |
| `condition` | `value` *carries* 1..1, `if` yesno 1..∞ | `out` | `carries`: points \| count \| factor, `mode`: all \| any, `otherwise` | value if the yes/no hold, else `otherwise` |
| `floor` / `ceiling` | `in` points 1..1 | `out` | `value` | never lower / higher than |
| `rounding` | `in` points 1..1 | `out` | – | round half up |
| `factorConst` | – | `factor` | `factorMilli` | fixed factor (1100 = ×1.1) |
| `factorCount` | `count` 1..1 | `factor` | `factorMilli` | factor ^ count, exact; a count above 1000 acts as 1000 |
| `factorList` | `entries` list 1..1, `less` count 0..1 (1 if `lessMilli`>0), `needed` count 0..1 (1 if `deadAfterLive`) | `factor` | `factorMilli`, `lessMilli`, `floorMilli`, `kindField`, `zoneField`, `rightZone{live,dead}`, `liveKind`, `deadKind`, `deadAfterLive` | one factor per entry in the right zone (a dead one only after `needed` live ones counted), reduced by `lessMilli` per `less`, never below `floorMilli` |
| `multiply` | `points` 1..1, `factors` factor 1..∞ | `out` | – | points × each factor in link order |

### Final

`final`: in `score` points 1..1, `raw` points 0..1 (the raw score shown with a run), `time` time 0..1. No outputs. Exactly one per graph.

## Binds

`binds` ties an input node to a field the adapter of the league fills from the judge payload and the map. The value must fit the node type; a bind that does not (for example `line.exit` on a `count`) is cleared with a note and the node scores with its default (no, 0, no rows, no time; a wired `time` input without a value gives time `None`, not 0).

| league | bind | node type |
|---|---|---|
| line | `line.items.gap`, `.speedbump`, `.intersection`, `.ramp`, `.obstacle`, `.seesaw` | `ticks` (rows `{done, n}`) |
| line | `line.stretches` | `list` (rows `{tiles, reached, lop}`, one per checkpoint) |
| line | `line.last_stretch` | `list` (one row `{tiles, lop}`) |
| line | `line.lops_evac`, `line.lops_total`, `line.live_victims` | `count` |
| line | `line.victims` | `list` (rows `{kind, zone}` in the order rescued: `kind` live\|dead, `zone` green\|red) |
| line | `line.exit`, `line.showed_up` | `tick` |
| maze | `maze.items.checkpoint`, `.speedbump`, `.ramp`, `.steps` | `ticks` |
| maze | `maze.blue` | `list` (rows `{visits}`) |
| maze | `maze.victims` | `list` (rows `{type, allowed, scored, tile, kits}`) |
| maze | `maze.lops`, `maze.misidentifications` | `count` |
| maze | `maze.exit` | `tick` |
| simulation | `sim.score` | `count` |
| simulation | `sim.time` | `time` |

## Line: evacuation lack of progress

The spec wires the evacuation count into "the stretch's per-tile table", but `table` takes a list, not a count. In real maps `EvacuationAreaLoPIndex` equals the checkpoint count, which is the last stretch's own slot, so a graph that sums the stretch lists and also counts the evacuation input would count that slot twice. The bundled Line graphs therefore:

- keep `lop` in every stretch row as its own slot, so the evacuation stretch's tile points drop, as before;
- feed `line.lops_evac` only into the `factorList` (`less` port);
- read the −5 per lack of progress from one more bound count, `line.lops_total` (every slot).

`final.time` for Line and Maze is unwired: their adapters never set a time.

## Breakdown

A run result holds the score, the raw score and the time as integers. Its breakdown lists, in evaluation order, the first output of each calculation node whose value is not neutral (points ≠ 0, count ≠ 0, factor ≠ 1; `yesno` is left out). A whole value is an integer, any other exact value is `{"n": …, "d": …}`.

## How today's schema-1 definition maps onto it

| schema 1 | graph |
|---|---|
| element (map item, `check`, fixed points) | `ticks` → `pointsPer` |
| element, `times_map_count` | `ticks` with `countAs: number` |
| element `by_attribute` / `by_attempt` / `by_quantity` / `per_tile_by_attempt` | `list` input → `table` (`category` / `attempt` / `quantity` / `perTile`) |
| `max_per_instance` (attribute), `max_total` | `table.capField`, `table.totalCap` |
| element `requires` (an input) | `condition` on the element's points |
| `children_of` (rescue kits) | a field of the parent's `list` (`kits`, `capped`, `max: {field: "allowed"}`), a second `table` on the same list with `rowsWhere` = the parent's tick |
| counter | a `count` input, or a `list` field; totals via `rowCount` + `sum` |
| bonus (`constant`, `terms`, `min`, `max`, `when`) | `bonus` (+ `floor` / `ceiling`, + `condition`) |
| `terms` of kind count / first_visit / element_points / counter | `table.units`, `rowCount`, the element's points, a count input, each through `pointsPer` |
| multiplier, `constant_milli` (+ `when`) | `factorConst` (+ `condition`), `multiply` |
| multiplier, `ordered_choices` | `list` input → `factorList`, `multiply` |
| deduction | `deduction` into a `sum` |
| `final.rounding` | a `rounding` node, or none |
| `final.min` / `max` | `floor` / `ceiling` before Final |
| `final.raw_score: before_multipliers` | wire that sum into Final's `raw` |
| `time_limit_seconds` | `time.limit`, wired to Final's `time` |

Old schema-1 rows are not converted; a reader refuses them. Version 1 rule graphs are upgraded when read (see the top).

## Versioning

`format` + `version`. A reader of version N refuses a higher version (`GraphFormatError`). Unknown settings keys are ignored on read and kept on write. Node types are never repurposed; a new meaning is a new type. Settings stay integers (thousandths for factors) so that a stored graph never depends on float parsing.
