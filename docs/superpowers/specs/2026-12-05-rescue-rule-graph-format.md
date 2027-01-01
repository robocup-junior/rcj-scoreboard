# Rule graph format

**Current: version 4** (the "Version 4" section). Everything after "Versions 1 and 2 (history)" describes the node catalogue of versions 1 and 2, which is gone: the Rescue-specific nodes (`pointsPer`, `table`, `factor*`, `condition`...) no longer exist. A reader accepts only the current version: when the format changes, a stored rule set is rebuilt in the rule builder, not converted. Why and how it was decided: `2026-12-08-rescue-rule-graph-math-nodes.md`.

## Version 4

A rule set is a graph of **input nodes** (what the judge records), **generic math nodes** and exactly one **Final score** node, joined by **links** that carry a **number** or a **yes/no**. There are no points, counts, factors, time or list wire types: a value is a number (an exact `Fraction`, shown with at most 6 decimals) or a yes/no, and its *shape* is a **scalar** or a **column** (one value per row of one List input, worked out from the wiring and shown as `per row`). A scalar combines with a column row by row; two columns of different Lists do not combine. Code: `rescue/rules/graph/` (`model` and `fields` read, `catalogue` and `nodes` the types, `check`, `evaluate`, `units`, `summary`, `dryrun`).

The JSON envelope is as in version 2 below, with `"version": 4`, nodes `{id, type, label, settings, binds?, pos?}` and links `{id, type, from: {node, port}, to: {node, port}, settings?}`. Link `type` is `number` or `yesno` (the type of its two ports). Links have no `cap` any more: use a Lowest node. Every `settings` value is a string, an integer, a bool, a list or an object; a decimal is a **string** such as `"1.4"` (at most 6 decimals) so a stored graph never depends on float parsing.

### Node types (27)

Inputs (outputs only; each also has `label` and `binds`):

| type | ports | settings | meaning |
|---|---|---|---|
| `tick` | `value` yesno | - | a yes/no |
| `ticks` | `ticked` number | none | how many ticks were done |
| `count` | `count` number | `min`, `max` (null = open) | a whole number |
| `capped` | `count` number | `max` (>= 1) | 0..max |
| `time` | `time` number | `limit` (seconds, null = none) | seconds; an unrecorded time is `none` and only survives to Final's `time` |
| `list` | one column per field (`shape: row`) | `fields: [{key, label, kind: tick\|count\|capped\|number\|choice, min?, max?, options?: [{key, label}]}]` | rows with fields. A `tick` field gives a yes/no column, `count`/`capped`/`number` a number column, a `choice` one yes/no column per option, port label `<field>: <option>`. A `count`, `capped` or `number` value is held to the field's `min` and `max` (each a whole number, or empty = open; the check refuses anything else and scoring treats a stored non-number bound as open; `capped` never goes below 0). Every whole-number setting (`min`, `max`, `limit`, a field's `min`/`max`) is at most 2147483647 in size: the check refuses more, and scoring holds a stored one to it. |

Numbers and arithmetic (elementwise: scalar or column):

| type | ports in | out | settings |
|---|---|---|---|
| `number` | - | `value` | `value`: decimal string |
| `add` | `terms` 1..* | `out` | - |
| `subtract` | `a`, `b` | `out` | - |
| `multiply` | `factors` 1..* | `out` | - |
| `divide` | `a`, `b` | `out` | - (a zero divisor gives 0 when judging; the dry run refuses it) |
| `power` | `base`, `exponent` | `out` | - (exponent floored and clamped to 0..1000) |
| `min` (Lowest), `max` (Highest) | `values` 2..* | `out` | - |
| `round` | `in` | `out` | - (half up, toward +infinity) |
| `compare` | `a`, `b` | `result` yesno | `op`: `gt` \| `gte` \| `lt` \| `lte` \| `eq` |
| `if` | `condition` yesno, `then`, `else` | `out` | - |
| `and`, `or` | `inputs` yesno 1..* | `result` yesno | - |
| `not` | `in` yesno | `result` yesno | - |

Over columns:

| type | in | out | meaning |
|---|---|---|---|
| `sum`, `product` | number column | number | the rows added / multiplied |
| `count_yes` | yes/no column | number | how many rows say yes |
| `running_count` | yes/no column | number column | yes rows **before** this row |
| `running_sum` | number column | number column | sum over **earlier** rows |
| `lookup` | `index` number | number | `values`: list of decimal strings; the index is floored and clamped to `0..len-1` |

Final: `final` with `score` 1..1, `raw` 0..1 and `time` 0..1 (all number), no outputs; exactly one per graph.

### Check

Errors: not exactly one `final`; a link whose port is missing or runs the wrong way; a type mismatch (a yes/no into a number input or the reverse; wiring is refused up front by the same rule, with the reason); an input port below `min` or above `max`; a cycle; a node that does not lead to the Final score. And, specific to this version:

| code | when |
|---|---|
| `fraction-at-final` | a value that may be a fraction (a Number with decimals, Divide, Power of such a base, anything that adds, multiplies, chooses, sums, runs or looks one up) reaches `final.score` or `final.raw` without a `round`. Fix: add a Round node. `round`, `count_yes`, `running_count` and `compare` make whole numbers |
| `column-at-final` | a column reaches Final. Fix: add a Sum or a Count yes |
| `needs-column` | a Sum, Product, Count yes or running node gets a single value |
| `column-mismatch` | one node combines columns of two different Lists |
| `divide-by-zero` | a Divide whose divisor is a Number 0 |
| `exponent-fraction` | a Power whose exponent may be a fraction |
| `number-value`, `lookup-empty`, `capped-max` | a missing or bad setting (a Number has at most 40 digits; a Look up at most 1000 numbers) |
| `key-chars` | a List field key or a choice option key contains `/` or `.` (ports are `<field>.<option>`) |

Warnings (notes): an input nothing scores, an input with no `binds` ("always scores its default"). Each problem carries node ids, link ids and the key of the pop-up field it belongs to.

### Evaluation

Topological order; a node runs when everything wired into it has run. Unbound inputs score their default (Tick no, Count 0, Ticks 0, List no rows, Time none). `and` of nothing is yes, `or` of nothing is no. The result is `final.score`, `final.raw` (the optional raw input, else the score) and `final.time`. Nothing uses floating point. A breakdown lists the non-neutral values in evaluation order.

**Size limits.** A number a node produces has at most 40 digits in its numerator and in its denominator (`MAX_DIGITS`); a node that would go over (Power is refused before it computes) is a `NodeError` naming it, "The value of “X” is too large.", in the dry run and when judging alike. Final's `score` and `raw` must lie within ±2147483647 and `time` within 0..2147483647 (what the run columns hold): a Final outside that is a `NodeError` too, so judging, Re-score and Try show a sentence ("The rules cannot score this run") and never store the value.

### Election rules (scopes `election-stand` and `election-vote`)

A graph whose `league` is `election-stand` or `election-vote` is an election rule of a region (`regional/rules/`): it answers yes or no for one person in one election. It holds the generic nodes `number`, `compare`, `and`, `or` and `not`, the input nodes below and exactly one final node; every other node type is a `wrong-scope` error there, and these types are a `wrong-scope` error in every other graph. An input is a fact about the person; the app works it out (`regional.rules.facts`) and hands it in as the node's run value.

| type | settings | outputs |
|---|---|---|
| `seat_now` | `role` (`any`, `chair`, `league_rep`, `member`), `branch` (`election`, `any`, `junior`, `major`), `league` (`election`, `any` or a league key) | `holds` yes/no |
| `seat_terms` | as `seat_now`, and `break_years` (1 to 100): a break shorter than that does not start the count again | `terms` number |
| `seat_years` | as `seat_now` | `years` number (whole years since the last term ended; 0 while it runs and for none), `ever` yes/no |
| `region_part` | none | `has` yes/no |
| `team_mentor` | `league` (`election`, `any` or a league key) | `is` yes/no |
| `institution_admin` | none | `acts` yes/no |
| `slot_position` | `position` (`trustee`, `executive`, `committee`) | `holds` yes/no: always no until the scoreboard can read the slot manager; the check adds the note `slot-manager` |

Final: `may_stand` (scope `election-stand`) or `has_vote` (scope `election-vote`, setting `votes`: `one` vote each, or `team` for one vote for each confirmed team the person mentors), each with the input `answer` 1..1 (yes/no). `evaluate_answer(graph, facts)` gives the answer and every node's outputs. A node that does not lead to the final node is a note here, not an error. The dry run asks the rule about a person every fact is true of and about one with none.

### Binds

Unchanged: the table under "Binds" below still names the adapter value for each bundled input.

### Versioning

`format` + `version`. A reader accepts only the current version (4); any other, older or newer, raises `GraphFormatError` and the stored rule set is unreadable ("This rule set is in an older format. Rebuild it in the rule builder."): judging says it has no scoring rules, and the rule builder opens an empty graph. There is no conversion. Node types are never repurposed; a new meaning is a new type.

## Versions 1 and 2 (history)

Version 2 removed the map-item concept: type `tickMap` became `ticks`; `mapItem`, a list's `rows` source and a list field's `by` are gone. Version 1 is no longer read.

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
tick → boolean · ticks → `[{done}]` · count / capped / time → number · list → array of row objects keyed by field key.

## Node types

Settings are the whole `settings` object; every key has a default (`GraphEngine.NODES[type].defaults()`).

### Input nodes (output only)

| type | ports out | settings | judge screen shows |
|---|---|---|---|
| `tick` | `value` yesno | – | a yes/no |
| `ticks` | `ticked` count | none | a list of done / not done ticks; gives how many were ticked |
| `count` | `count` count | `min`, `max` (null = open) | a stepper |
| `capped` | `count` count | `max` (≥ 1) | a 0..N picker |
| `list` | `rows` list | `fields: [{key, label, kind: tick\|count\|capped\|number\|choice, options?: [{key,label}], max?: n, min?: n}]` | a table of rows with those fields |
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
| line | `line.items.gap`, `.speedbump`, `.intersection`, `.ramp`, `.obstacle`, `.seesaw` | `ticks` (one row `{done}` per tick) |
| line | `line.stretches` | `list` (rows `{tiles, reached, lop}`, one per checkpoint) |
| line | `line.last_stretch` | `list` (one row `{tiles, lop}`) |
| line | `line.lops_evac`, `line.lops_total`, `line.live_victims` | `count` |
| line | `line.victims` | `list` (rows `{kind, zone}` in the order rescued: `kind` live\|dead, `zone` green\|red) |
| line | `line.exit`, `line.showed_up` | `tick` |
| maze | `maze.items.checkpoint`, `.speedbump`, `.ramp`, `.steps` | `ticks` |
| maze | `maze.blue` | `list` (rows `{visits}`) |
| maze | `maze.victims` | `list` (rows `{type, state, scored, tile, kits}`: `type` is `smiley` for a letter victim and `other` for a cognitive one, `state` is `harmed`, `stable` or `unharmed`, `dummy` for a dummy target) |
| maze | `maze.lops`, `maze.misidentifications` | `count` |
| maze | `maze.exit` | `tick` |
| simulation | `sim.score` | `count` |
| simulation | `sim.time` | `time` |

Rows of the Line item inputs: a map tile with n of an intersection, ramp, obstacle or seesaw gives n rows that share the judge's one done mark; a gap or a speed bump gives one row per tile whatever n. Maze items are one row per element. A Ticks node only counts the done rows. In Line Entry (decided from the league, `wanted_variant(stage) == "entry"`, not from the graph) consecutive ramp tiles are one ramp: `observe(run_map, payload, entry=True)`.

## Line: evacuation lack of progress

The spec wires the evacuation count into "the stretch's per-tile table", but `table` takes a list, not a count. In real maps `EvacuationAreaLoPIndex` equals the checkpoint count, which is the last stretch's own slot, so a graph that sums the stretch lists and also counts the evacuation input would count that slot twice. The bundled Line Entry 2026 graph therefore (Line 2026 as built in the rule builder has no `line.lops_evac`, `line.lops_total`, `line.last_stretch` or `line.showed_up` input; see the math-nodes spec):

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
| element, `times_map_count` | `ticks`: the Line adapter gives a tile with n of a weighted item n rows on the judge's one mark |
| element `by_attribute` / `by_attempt` / `by_quantity` / `per_tile_by_attempt` | `list` input → `table` (`category` / `attempt` / `quantity` / `perTile`) |
| `max_per_instance` (attribute), `max_total` | `table.capField`, `table.totalCap` |
| element `requires` (an input) | `condition` on the element's points |
| `children_of` (rescue kits) | a field of the parent's `list` (`kits`, `capped`), a second `table` on the same list with `rowsWhere` = the parent's tick |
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

Old schema-1 rows and graphs of another version are not converted; a reader refuses them.

## Versioning

`format` + `version`. A reader accepts only the current version (4); any other, older or newer, raises `GraphFormatError` (see the first Versioning section above: there is no conversion). Unknown settings keys are ignored on read and kept on write. Node types are never repurposed; a new meaning is a new type. A decimal is stored as a string, never a float, so a stored graph never depends on float parsing.
