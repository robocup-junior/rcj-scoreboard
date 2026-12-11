# Rescue rule graph: ordinary math nodes (format version 4)

> **Superseded in part (tests):** the per-set scoring tests and the parity with the legacy scorer named below were removed afterwards: the bundled rule sets are the rules' own data, and the tests keep only a load / check / dry-run smoke test for them (`rescue/tests/test_rules_graph_library.py`).

Amends `2026-12-05-rescue-rule-graph-design.md` and the format doc. Decided with the user after review 1 of #595: a rule set is built from generic parts. The Rescue-specific nodes (Points per, Deduction, Bonus, Sum, Fixed points, Factor fixed/count/list, Floor, Ceiling, Rounding, Condition, Table, Row count) are removed.

## Values and wires

A wire carries a **number** (exact `Fraction`) or a **yes/no**. Every value is either a **scalar** or a **column**: one value per row of one List input. A scalar broadcasts against a column; two columns of different lists are an error. There is no wire type for points, counts, factors, time or lists. A column is not a separate wire type: it is the *shape* of a value, worked out from the wiring and shown on the port (`per row`) and in the problem list.

Unbound inputs score with defaults (Tick no, Count 0, Ticks 0, List no rows, Time none). `none` (an unrecorded Time) survives only on the way from a Time node to Final's `time` port; any other node reads it as 0.

## Node types (27)

Inputs (unchanged semantics): `tick` (yes/no), `ticks` (number: how many rows were ticked; no settings), `count` (number; min, max), `capped` (number 0..max), `time` (number; limit), `list` (rows with fields; **outputs one column per field**: a `tick` field gives a yes/no column, a `count`/`capped`/`number` field a number column, a `choice` field one yes/no column per option, labelled `<field>: <option>`).

Constants and arithmetic (elementwise, scalar or column): `number` (setting `value`, an exact decimal string such as `"1.4"`, at most 6 decimals), `add` (terms 1..*), `subtract` (a, b), `multiply` (factors 1..*), `divide` (a, b), `power` (base, exponent), `min` (values 2..*), `max` (values 2..*), `round` (half up, toward +infinity), `compare` (a, b, setting `op`: `gt|gte|lt|lte|eq`), `if` (condition yes/no, then, else), `and` (1..*), `or` (1..*), `not`.

Over columns: `sum` (number column to scalar), `product` (number column to scalar), `count_yes` (yes/no column to number: how many rows say yes), `running_count` (yes/no column to number column: yes rows **before** this row), `running_sum` (number column to number column: sum over **earlier** rows), `lookup` (index number, elementwise; setting `values`: list of numbers; the index is floored and clamped to `0..len-1`).

One `final`: `score` 1..1, `raw` 0..1, `time` 0..1 (number).

## Rules

- **Whole numbers at Final.** "May be a fraction" is propagated: a `number` with decimals, `divide`, `power` of such a base, and anything that adds, multiplies, compares-and-chooses (`if`, `min`, `max`), sums, runs or looks up such a value. `round` makes a whole number; so do `count_yes`, `running_count` and `compare`. A value that may be a fraction reaching `final.score` or `final.raw` without `round` is the check error `fraction-at-final` ("add a Round node").
- **Divide.** The check refuses a divisor that is a constant `number` 0 (error `divide-by-zero`). At run time a zero divisor gives 0 so judging never fails; the dry run (`evaluate(..., strict=True)`) refuses it as a `NodeError` naming the node.
- **Power.** The exponent is floored to a whole number and clamped to `0..1000` (exact fractions, no hang). The check refuses an exponent that may be a fraction (error `exponent-fraction`) .
- **Value size and Final range.** Every number a node produces has at most 40 digits in its numerator and in its denominator, so a chain such as three Powers of 10^1000 cannot grow without bound: a node that would go over (Power is refused before it computes) is a `NodeError` "The value of “X” is too large." when judging as in the dry run, and a Number or a Look up value over 40 digits is a check error. A Look up has at most 1000 numbers. Final's `score` and `raw` must be within ±2147483647 and `time` within 0..2147483647 (what the run columns hold); outside that it is a `NodeError` naming Final, which judging, Re-score and Try report as "the rules cannot score this run". List field and option keys may not contain `/` or `.` (check code `key-chars`).
- **Mixing lists.** Inputs of one node that are columns of two different List inputs: check error `column-mismatch`. A reducer (`sum`, `product`, `count_yes`) fed a scalar, or `running_*` fed a scalar: `needs-column`. A column reaching Final: `column-at-final` ("add a Sum or Count").
- **And / Or of nothing**: `and` of no values is yes, `or` of no values is no (the ports require at least one anyway). Links have no `cap` any more: use `min`.
- **Types**: yes/no into a number port, or the reverse, is refused by `can_connect` as before. Use `if` to turn a yes/no into numbers.

## How today's rules are built

The Line recipes below are the ones of Line Entry 2026 (and the old Line 2026), and the Maze ones the old Maze 2026 with its 8-kit total; the bundled Line 2026 and Maze 2026 are built differently, see the next section.

- **Per-tile points by try (Line):** list columns `reached` (yes/no), `tiles`, `lop` (numbers). `lookup(lop; [5,3,1,0])`, times `tiles`, `if(reached, that, 0)`, then `sum`. The last stretch is the same without the `if`.
- **Rescue-order multiplier (Line):** list `in_order` columns `kind: live`, `kind: dead`, `zone: green`, `zone: red`. `liveRight = and(kind live, zone green)`; `before = running_count(liveRight)`; `deadRight = and(kind dead, zone red, compare(before, gte, live victims on the map))`; `counted = count_yes(or(liveRight, deadRight))`; `factor = max(subtract(1.4, multiply(0.05, evacuation lack of progress)), 1.25)`; `multiplier = power(factor, counted)`; score `= round(multiply(points, multiplier))`.
- **Kits by quantity (Maze):** per scored victim `q = if(scored, min(kits, allowed), 0)`; `earlier = running_sum(q)`; `given = subtract(min(add(earlier, q), 8), min(earlier, 8))` (the 8-kit total in row order); points `lookup(given; [0,10,30])`; `sum`.
- **Victim by category (Maze):** index `add(if(type other, 2, 0), if(tile floating, 1, 0))`, `lookup(index; [5,15,10,30])`, `if(scored, that, 0)`, `sum`.
- **Blue tile by visit (Maze):** `if(compare(visits, gt, 0), lookup(subtract(visits, 1); [30,20,10,0]), 0)`, `sum`. The first-visit count is `count_yes(compare(visits, eq, 1))`.
- **Floor / ceiling:** `max(x, 0)` / `min(x, 100)`.

## Bundled Line 2026 and Maze 2026 (as built in the rule builder)

Rescue Line 2026 (60 nodes, 67 links) and Rescue Maze 2026 (79 nodes, 107 links) in the library are the graphs the rule builder produced, exactly as built, not conversions of the old implementation. They are read with fixed assumptions: every field has 2 live victims and 1 dead victim (node `number1` = 2 live victims), "showed up" is a constant 5 (`fx_5.out`; it will become a judge-screen step: the judge ticks it on the title screen and advancing gives the 5 points, and a no-show button will count the run at 8 minutes), and three inputs have no bind yet: Line "Stretch from last checkpoint" (`list1`) and "Time" (`time1`), Maze "Time" (`time1`); the map builder or the judge screen will bind them later. Until then they give no rows and no time (the graph check notes them as `no-binds`).

How it scores, which differs from the old Line 2026 implementation:

- Showed up (5) is always paid.
- Every stretch between checkpoints pays tiles x (5, 3, 1, 0 by lack of progress), whether its checkpoint was reached or not; there is no stretch after the last checkpoint.
- The exit bonus is 60 less 5 per lack of progress, never below 10, and needs the exit.
- Rescue order has no zone field: each live victim counts; a dead victim counts only when exactly 2 live ones were rescued before it (`running_count` of live victims equal to `number1`).
- The multiplier is 1.4 less 0.05 per lack of progress of `list1`, never below 1.25, to the power of the victims that count; the score is rounded half up.

Maze 2026 differs from the old implementation too:

- Victims pay 5 / 15 (smiley, linear / floating tile) and 10 / 30 (cognitive); a letter victim is a smiley, and the row has the victim's `state` (harmed, stable, unharmed) instead of the allowed kits.
- Kits: a harmed victim pays 0 / 10 / 30 for 0 / 1 / 2 kits, a stable one 10 for 1 kit, more are not paid, and there is no 8-kit total for the run.
- The reliability bonus (10 per identified victim and per kit, 10 per blue tile visited once, minus 15 per lack of progress) never goes below 0. The exit bonus (with the exit) is 10 per identified victim and per first-visit blue tile, plus 5 per stair and per ramp ticked.
- Blue tiles pay 30 / 20 / 10 / 0 by visit, each misidentified victim takes 5 off, and the whole score is `max(Total, 0)` (`max1`, the floor the user added): 3 misidentifications and no points score 0.

Existing scored Line and Maze runs would score differently if re-scored; nothing is deployed. The legacy oracle and fixtures of these two sets are gone. Line Entry 2026, Simulation 2026 and the Technical Challenges keep their graphs.

## Versions

`VERSION` is 4 (version 4: a Ticks node lost its `countAs` and `perRun` settings; the Line adapter gives a tile with n of a weighted item n rows and Line Entry's one-ramp-per-run comes from the league). `model.read` accepts only the current version and raises `GraphFormatError` for any other: a stored rule set of another version is not converted, it is rebuilt in the rule builder. The content hash is of the stored graph as it is (node `pos` dropped), readable or not.
