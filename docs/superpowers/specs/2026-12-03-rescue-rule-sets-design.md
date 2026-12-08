# Rescue rule sets: editable scoring rules (design)

Status: approved for phase 1 by the main session, 2026-12-03. Issue: see the PR.

The definition format, the engine and the editor are superseded by [2026-12-05-rescue-rule-graph-design.md](2026-12-05-rescue-rule-graph-design.md); the data model, library, versions, stage links and re-scoring stay.
Map item types (below) are gone from the rule set: the graph format version 2 has none, and the later map editor owns them.

Amendments after approval (main session) and decisions made while building are marked **(built)**.
Research behind it (local, not in the repo): `project-map/rules-research/current-scoring.md`
(today's code, input space for the differential test) and `scoring-elements.md` (2024/2026
rule PDFs, generalization primitives).

## Goal

Scoring for Rescue Line, Maze and Simulation is hard-coded in `rescue/judging.py`. Replace the
constants and league branches with **rule sets**: data that names every scoring element, its
points, when it counts, its limits and its dependencies, plus the order in which the run score is
assembled. Rule sets live in a site library (one per league, kind and year) and are copied into a
tournament, where the host adjusts them, like document templates and inspection checklists.

Non-negotiable: **with the bundled 2026 rule sets, every run scores exactly as today** (score,
raw_score, time_seconds), proven by a differential test against the current scorers.

## Words

- **Rule set**: one league + kind + year, e.g. "Rescue Line 2026", "Rescue Maze Technical
  Challenge 2026". Kinds: `standard` (main competition), `technical_challenge`, `superteam`
  (modelled, no stage uses it yet).
- **Scoring element**: one thing that earns or loses points (gap tile, victim identification,
  rescue kit, blue tile, checkpoint section, exit bonus...).
- **Counter**: a number the judge records that is not itself worth points (lack of progress,
  misidentifications). Elements and bonuses refer to counters.
- **Instance**: one occurrence of an element on the field (one gap on path position 7, the victim on
  the top edge of tile 3,1,0). Instances come from the map; the judge marks what was achieved.

UI text: "Rules", "rule set", "scoring element", "bonus", "multiplier", "deduction". Never "event".

## Data model (rescue app; fold into `rescue/migrations/0001_initial.py`, no new migration file)

```
RescueRuleSet
  tournament   FK null      # NULL = site library; set = the tournament's own copy
  source       FK self null # library row this copy came from (SET_NULL, related_name="copies")
  league_type  line | maze | simulation
  kind         standard | technical_challenge | superteam
  year         PositiveSmallInteger
  name         Char         # "Rescue Line 2026"
  variant      Char blank   # "entry" for Line Entry / Maze Entry, else ""
  notes        Text blank   # e.g. open questions in the PDF ("80 points: per turn or total?")
  definition   JSON         # the rules, schema below
  archived     bool
  created_at / updated_at
  unique: (tournament, name) among non-archived, library rows too (tournament NULL)

RescueRuleSetVersion          # immutable, like inspection.ChecklistVersion
  rule_set     FK CASCADE
  number       PositiveInt    # 1, 2, ... per rule set
  content_hash Char(64)       # sha256 of the canonical definition JSON
  definition   JSON           # frozen copy
  created_at
  unique: (rule_set, number), (rule_set, content_hash)

Stage link: one rule set per Rescue run stage (line/maze/simulation now; technical challenge in
phase 2). Store it on the existing per-stage Rescue config if there is one, else a small
`RescueStageRules(stage OneToOne, rule_set FK PROTECT)` row. The rule set must belong to the
stage's tournament and match the league type.

RescueRun.rule_version  FK RescueRuleSetVersion null, PROTECT   # the rules this run was scored with
RescueRun.judge_log     gains "breakdown": [{element, label, points}] for display/audit
```

`current_version()` writes a version lazily from the content hash when a run is scored, so runs keep
the exact rules they were scored with, and editing a rule set never changes stored scores. It is
get-or-create safe under concurrency: the unique (rule_set, content_hash) decides, a loser re-reads
(a PostgreSQL test runs two first scorings at once: one version, no error).

**No creation while scoring (built, amendment 1).** A run stage gets its tournament copy of the
default rule set (named per league type and variant in `library.DEFAULTS`: Rescue Line 2026, Rescue
Line Entry 2026, Rescue Maze 2026, Rescue Simulation 2026; if that library row is missing only it is
loaded from the bundle, so edited library rows are never reset and a rule set a site admin makes
cannot become the default; the rest of the library appears when a site admin loads the bundle) when the stage is saved: a `post_save` signal on `core.Stage`
for Rescue stages calls the idempotent `ensure_stage_rules(stage)`, so provisioning, the stage form,
CMS import and tests are all covered, and existing stages need no migration. `rule_set_for(stage)`
never creates: a stage without a rule set makes the judge POST refuse with "This stage has no
scoring rules yet". Copying a tournament's setup (`core/setup/copy_tournament.py`) copies each
stage's rule set (edits included, `source` kept) and replaces the default the signal gave the new
stage, so there is one rule set per stage.

## The definition (JSON, `"schema": 1`)

Validated by `rescue/rules/schema.py` (a validator over the plain dict, no new dependency;
**(built)** no dataclass layer: the engine reads the dict). The editor never shows JSON; it edits
these parts through forms.

**No floats (built, amendment 2).** Every non-integer number is integer thousandths so the canonical
JSON and its content hash are stable: `factor_milli: 1400`, `floor_milli: 1250`,
`minus_per_counter: {"counter", "section", "milli": 50}`, an area table `{"2": 1250}`, a constant
multiplier `{"constant_milli": 1100}`. The validator rejects any float. The editor shows decimals
("1.4") and converts exactly with `Decimal`; more than 3 decimals is refused, never rounded.
`arithmetic: "milli"` on an ordered multiplier reproduces Line's product-of-thousandths as a float
bit for bit; other multipliers use exact `Fraction` arithmetic.

```
{
  "schema": 1,
  "time_limit_seconds": 480,          # null = no limit; Simulation 600 cap lives here
  "map_items": [ ...see Map item types... ],
  "counters": [                       # judge-recorded numbers, no points by themselves
    {"key": "lop", "label": "Lack of progress", "scope": "section" | "run", "min": 0}
  ],
  "inputs": [                         # judge-ticked run-level facts
    {"key": "exit", "label": "Exit bonus reached", "kind": "check"},
    {"key": "showed_up", "label": "Showed up", "kind": "check"},
    {"key": "manual_score", "label": "Score", "kind": "number", "min": -1000}
  ],
  "elements": [ ...see Element... ],
  "bonuses": [ ...see Bonus... ],
  "multipliers": [ ...see Multiplier... ],
  "deductions": [ ...see Deduction... ],
  "final": {"rounding": "half_up" | "none", "min": null | int, "max": null | int,
            "raw_score": "before_multipliers" | "final"}
}
```

### Map item types (the contract a map builder reads)

A rule set lists the **map item types** its maps carry. A type names something *placed on the map*;
a scoring element with `source: {"map_items": <key>}` scores the items of that type, and the key
must be declared here (`schema.validate` refuses an element, or a table by category, that reads a
type or attribute the rules do not have). The adapters map today's map JSON onto these types, so
scoring is unchanged: the bundled keys equal the names the adapters already emit.

```
{"key": "victim", "label": "Victim",
 "where": "tile" | "tile_edge" | "path" | "map",   # on a tile, on a tile edge, at a position along the
                                                   # path (a Line checkpoint), or a count for the whole map
 "repeats": true,                                  # a tile can hold several (a Maze tile: up to four victims)
 "attributes": [                                   # what each item has; integers only
   {"key": "victim_class", "label": "Victim type", "set_by": "map",
    "values": [{"key": "letter", "label": "Letter victim"}, {"key": "other", "label": "Cognitive or coloured victim"}]},
   {"key": "kits_allowed", "label": "Rescue kits allowed", "set_by": "map", "number": true},
   {"key": "tile_class", "label": "Tile type", "set_by": "judge",
    "values": [{"key": "linear", "label": "Linear tile"}, {"key": "floating", "label": "Floating tile"}]}]}
```

- An attribute is a choice of `values` or a whole `number`. `set_by: "map"` attributes come from the
  map (a victim's type; the rescue kits its health status allows, derived from its rings);
  `set_by: "judge"` attributes are recorded on the judge screen (a linear or floating tile).
- Bundled types: Line: gap, speed bump, intersection, ramp, obstacle, seesaw (on a tile),
  checkpoint (along the path; the stretches between checkpoints are cut at it) and live and dead
  victims (`where: "map"`, a count for the whole map: the evacuation condition's
  `map_attribute: "live_victims"` reads it, and `schema.validate` refuses a `map_attribute` the rules
  do not declare as a map-level type; an element cannot score one). Maze: checkpoint,
  speed bump, ramp, steps, blue tile (on a tile) and victim (on a tile edge, with the attributes
  above). Simulation has none.
- **Judge-only things are not map items.** A rescue kit is deployed by the robot and counted by the
  judge, so it is a child element of the victim (`source: {"children_of": "victim"}`, `judge:
  "count"`): the judge screen shows its count field under each scored victim, capped by
  `max_per_instance: {"by_attribute": "kits_allowed"}` (the kits the victim's health status allows)
  and by `max_total` (the run cap). The editor says exactly that on the element: "Recorded by the
  judge for each scored victim: Rescue kit, how many, at most as many as its rescue kits allowed".
- **Palette and scoring (future map builder).** The palette of a stage's map builder is the map item
  types of the stage's rule set, placed according to `where` and `repeats`, each with its
  `set_by: "map"` attributes; scoring then follows from the elements that read those types. Today's
  map editors keep working unchanged and are not driven by this list yet.
- The editor has a **Map items** tab: add, edit (name, where it sits, several per tile, one row per
  attribute value, "set by") and remove; a type an element uses cannot be removed (the message names
  the elements), and an element's "Comes from" picks a type by its label. A type the current maps do
  not carry matches nothing until a map builder places it.

### Element (points from the field)

```
{
  "key": "gap", "label": "Gap tile", "group": "Hazards",
  "source":  {"map_items": "gap"}             # items of a map item type declared in "map_items"
           | {"sections": "checkpoints"}      # Line: tiles between checkpoints
           | {"children_of": "victim_id"}     # rescue kits belong to a victim
           | {"run": true},                   # one per run (TC achievements)
  "judge":   "check" | "count" | "visits" | "choice",   # what the judge records per instance
  "choices": [{"key": "level1", "label": "Level 1", "points": 100}, ...],   # judge = choice
  "points":  10                                         # fixed per achieved instance
           | {"by_quantity": {"1": 10, "2": 30}}       # value by how many (kits per victim)
           | {"by_attempt": [30, 20, 10, 0]}           # value by visit/attempt number
           | {"per_tile_by_attempt": [5, 3, 1, 0], "attempt_counter": "lop"}   # sections
           | {"by_attribute": ["victim_class", "tile_class"],
              "table": {"letter|linear": 5, "letter|floating": 15, "other|linear": 10, "other|floating": 30}},
  "times_map_count": false,       # true: points x the instance's map count (Line intersections)
  "count_unit": "instance" | "consecutive_run",   # Line Entry / 2024: one ramp per run of ramp tiles
  "max_per_instance": null | int | {"by_attribute": "kits_allowed"},
  "max_total": null | int,        # Maze: 8 kits in the whole run, in canonical instance order
  "requires": [Condition, ...],   # all must hold for the instance to count
  "multiply_by_attribute": null | {"attribute": "area", "table": {"1": 1, "2": 1.25, "3": 1.5, "4": 2}}
}
```

### Condition (dependencies)

```
{"parent_achieved": true}                      # kit counts only if its victim was identified
{"input": "exit"}                              # Line: last section only with the exit bonus
{"counter_at_least": {"of": "live_rescues", "map_attribute": "live_victims",
                       "only_when": {"kind": "dead"}}}
                                               # Line: dead victim factor only after all living ones
                                               # ("live_rescues" is a tally of the multiplier, see below)
{"choice_is": {"attribute": "zone", "equals_attribute": "expected_zone"}}
                                               # Line: living victim to green, dead victim to red
{"any": [Condition, ...]}                      # e.g. showed_up OR running total > 0
{"total_positive": true}
```

### Bonus (a sum of counts, added to the running total)

```
{"key": "reliability", "label": "Reliability bonus", "when": [Condition] | [],
 "constant": 0,
 "terms": [{"count": "victim_id", "times": 10},
           {"count": "rescue_kit", "times": 10},
           {"count": "blue_tile", "where": "first_visit", "times": 10},
           {"counter": "lop", "times": -15},
           {"element_points": "section_tiles", "where": "last_section"}],
 "min": 0, "max": null}
```
Line exit bonus = `{"constant": 60, "terms": [{"counter": "lop", "times": -5}], "min": 0,
"when": [{"input": "exit"}]}`; the last section's tile points are the section element with
`requires: [{"input": "exit"}]` on the last section. Showed up = constant 5 with
`when: [{"any": [{"input": "showed_up"}, {"total_positive": true}]}]`, placed after the exit bonus.

**Adapter vocabulary (built).** The adapters fix the names a rule set may refer to: map items per league
(`map_items:<kind>`: Line gap, speedbump, intersection, ramp, obstacle, seesaw; Maze checkpoint,
speedbump, ramp, steps, blue, victim), sections (`sections:checkpoints`, `sections:last`), the
counters `lop` and `misidentification`, the inputs `exit`, `showed_up` and `manual_score`, the ordered
list `rescue_order` and the map attribute `live_victims`. Instances carry the attributes the rules
read (`count`, `tiles`, `section`, `victim_class`, `tile_class` (judge-set per tile), `kits_allowed`).
`{"run": true}` elements read `run:<element key>` instances (the Technical Challenge adapter of phase
2); an element with `from_input` points needs none.

### Multiplier (applied to the running total)

```
{"key": "evacuation", "label": "Evacuation zone multiplier",
 "source": {"ordered_choices": "rescue_order"}   # judge records an ordered list
         | {"input": "exit_bonus_percent"} | {"constant": 1.1, "when": [...]},
 "per_occurrence": {"factor": 1.4,
                    "minus_per_counter": {"counter": "lop", "section": "evacuation", "times": 0.05},
                    "floor": 1.25,
                    "requires": [Condition, ...]},
 "arithmetic": "milli"}   # factors as integer thousandths, product / 1000^n as float: today's Line
```

### Deduction

```
{"key": "misidentification", "label": "Misidentified victims", "counter": "misidentification", "points": -5}
```

A deduction has no limit of its own: floors and limits live on things that add up or compute (a
bonus's `min`/`max`, a multiplier's `floor_milli`, and `final.min` / `final.max`). "The score is
never below 0" is `final.min = 0`, applied after the deductions; `schema.validate` refuses any other
key on a deduction. When the limit changes the total, the breakdown gets a "Lowest possible score"
(or "Highest possible score") line with the difference.

### What counts towards the Final score

Every element, bonus, multiplier and deduction may carry `counts: false` (absent = true, so the
bundled sets score exactly as before). The engine still evaluates the item and records it in the
breakdown (marked `counts: false`, so a judge screen or score sheet shows it as recorded) but leaves
it out of the total. A bonus that adds up the points of an element cannot count while that element
does not: `validate` refuses it at the element's tick. Time as the tie-break is a fixed rule of the
ranking, shown as a note. The Final score tab builds the plain-words formula (`rules/formula.py`)
from the rule set each time the page is drawn (Add, Remove, Try, Save), not while typing; a worked
example is not built.

### What `validate` refuses

`schema.validate` checks the shape (known keys, whole numbers, references to counters, inputs, map
items, elements and map-level counts), that a parent element is listed before its children, that a
per-tile list sits on the stretches between checkpoints and a choice on a run source. Last, when
nothing else is wrong, `dryrun` scores a synthetic run that touches every element, counter, choice
and category of the rules (and one that recorded nothing) and refuses the set, at the item that
fails, if the engine raises. A counter the adapter does not fill counts as 0; a missing category row
scores 0 points and a missing scale row x1. These are what `validate` covers; it cannot know what a
judge screen or a map will actually record.

### Assembly order (fixed, documented in the editor)

1. Elements: each achieved instance's points (with by-attribute multipliers), honouring
   `requires`, `max_per_instance`, `max_total` in the adapter's canonical order.
2. Bonuses, in list order (each may read the running total).
3. `raw_score` = total now if `final.raw_score == "before_multipliers"`.
4. Multipliers, in list order.
5. Rounding (`half_up` = floor(x + 0.5), as today).
6. Deductions, in list order.
7. Clamp to `final.min` / `final.max`; time clamped to `time_limit_seconds`.

This order covers every rule in the research (Line, Maze, Simulation standard; all 2026 TC and
SuperTeam sheets). If a future rule needs another order, add a step type; never a free formula
language.

## Code layout (`rescue/rules/`, each file < 1,000 lines)

- `schema.py`: dataclasses, `validate(definition) -> list[str]` (unknown keys, references to
  missing elements/counters, dependency cycles, tables with gaps).
- `engine.py`: `evaluate(definition, observations) -> Result(score, raw_score, time_seconds,
  breakdown)`. League-agnostic, pure, no ORM.
- `adapters/line.py`, `adapters/maze.py`, `adapters/simulation.py`: map definition + judge payload
  -> `Observations` (instances with attributes and what the judge marked, counters, inputs,
  ordered choices, sections). The payload cleaning/validation the judge views do today moves here
  unchanged (same error messages). Canonical order: Maze tiles by key string, edges top, right,
  bottom, left (today's kit-cap order).
- `service.py`: `rule_set_for(stage)` (assigns the tournament copy of the matching library rule set
  on first use, loading the bundled library if empty, so existing stages need no data migration),
  `score_run(run, payload)` (adapter -> engine -> store score, raw_score, time, judge_log with
  breakdown, rule_version), `rescore(runs)`.
- `library.py` + `rescue/rules/library/rcj-rule-sets.json`: bundled templates, loaded by the same
  kind of site tool as the documents library; copy / update-from-library / used-by like
  `inspection/templates_lib.py`.
- Views, forms, templates for the library page, the tournament list, the editor and the Rules card.

`rescue/judging.py`'s `calculate_*` functions are deleted from production once the differential test
passes; a frozen copy moves to `rescue/tests/oracle/legacy_scoring.py` as the test oracle. The judge
views and screens keep their URLs, templates and posted payloads; only the scoring call changes.
Line Entry is read from the rule set (`count_unit` on the ramp element), not from the subleague.

## Bundled library (phase 1)

| Rule set | Content |
|---|---|
| Rescue Line 2026 | today's Line scoring exactly |
| Rescue Line Entry 2026 | as Line, ramp `count_unit: consecutive_run` |
| Rescue Maze 2026 | today's Maze scoring exactly (Maze Entry maps carry no terrain/victims, so the same rules) |
| Rescue Simulation 2026 | today's manual entry: number input, min -1000, time limit 600 s |
| Rescue Line / Maze / Simulation 2024 | the 2024 values from the research diff (shows year changes): Line counts a ramp once for all its inclined tiles; Maze letter 10/30 and coloured 5/15, kits 10 each (20 for two) with 12 carried, stairs 5, no blue tile points, reliability bonus without blue tiles and 10 per lack of progress, exit bonus 10 per victim; Simulation 9 minutes. The map's H/S/U/colored victims are not told apart (they score as "other" with no kits): written into `notes` |
| Rescue Line / Maze / Simulation Technical Challenge 2026 | the TC sheets as flat elements; ambiguous items written into `notes` |

**Intended difference (built).** An empty Line path (a map with no path tile) with the exit bonus and
3 or more lack-of-progress points scored positive points in the old code through a sign slip (-1 tiles x
a negative rate). The rules give 0. Pinned by a test; the differential test uses maps with a path.

## UI

- **Rules card** on the Rescue stage page (`templates/rescue/stage.html`), phase 1 on run stages
  (the main competition): "Rules · <rule set>", and a warning pill "N runs to re-score" when runs
  were scored before the last rule change. It opens the stage's **Rules page** (heading "<stage> ·
  Rules") with two tabs. *Active rule set*: a warning with **Re-score with the current rules**
  (confirm page listing old -> new score per run; runs without a judge log, e.g. imported or typed
  in by hand, are listed as not re-scorable), the rule set's name, Edit the rules, Choose another
  rule set, and its scoring elements. *Rule sets*: following docs/DESIGN.md § "Template library
  tab", this tournament's copies and the library, **narrowed to the stage's league** (same league
  type, variant and main competition), with only a Name search; the New card and "Copy to
  tournament" make a rule set for that league and return to the stage; "Use for this stage" makes
  a copy the stage's. Visible to staff who can configure the league. There is no tournament-wide
  rule set list; the **site library page** ("Rescue rule sets" under Settings, site admins) lists
  every library rule set and opens "Edit original".
- **Editor (built)**: one form per rule set with a tab per part (Scoring elements, Bonuses,
  Multipliers, Deductions, Counters and inputs, Final score) and one Save / Cancel bar. Add, Remove
  and the arrows change the draft the page shows; nothing is stored until Save (the page carries
  the draft), and leaving with unsaved edits asks first. No key, JSON or syntax is shown: closed
  choices (where an element comes from, what the judge records, the kind of points, categories,
  counters, inputs) are pick lists of labels, tables (points by quantity, attempt or category,
  choices, bonus parts, conditions) are editable rows, and a field only shows for the chosen way of
  scoring. A problem is shown at its field and opens its tab. Each item is a card with a one-line
  plain-language summary. "Try these changes" scores a stage's scored run (named by round, team and
  map) with the draft and shows the score of each item before and after, without storing; it is
  hidden in the library editor, which has no runs. A save that changes nothing changes nothing, so
  no new version appears. Saving a copy that runs were scored with creates the next version on the
  next scoring; nothing re-scores by itself.
- Judge screens unchanged in phase 1. Each element/counter/input carries enough (`judge`, `choices`,
  `source`, labels) to generate the judge screen from the rule set later.

## Verification

1. **Differential test** (`rescue/tests/test_rules_parity.py`): the legacy oracle vs
   `adapter + engine + bundled 2026 rule set`, asserting identical score / raw_score / time:
   - generated inputs (seeded random, a few thousand cases per league) over the input space in
     `current-scoring.md` §10: path lengths, items and counts per position, checkpoints (0, at index
     0, adjacent), LoPs 0..12 per section, evacuation index, rescue orders incl. skipped and
     dead-before-live, live victim count 0, exit/showed up, half-up rounding cases; Maze flags, blue
     visits 0..5, linear/floating, every victim type incl. Cognitive ring sums and legacy types,
     kit counts beyond caps and the 8-kit cap across tiles in key-string order, misidentification
     beyond the score; Simulation scores below -1000, times above 600 s;
   - every hand-built map/payload in `rescue/tests/test_judging*.py` and the `test_import_cms.py`
     fixture maps with generated payloads.
   Only after this passes is the old production path deleted.
2. Existing `rescue/tests/test_judging*.py` view tests stay green unchanged (same payloads, same
   errors, same stored values).
3. Engine unit tests per primitive (dependency, caps in order, by-quantity, by-attempt, multiplier
   floor, deduction floor, rounding); schema validation tests; versioning (edit after scoring keeps
   the old version on old runs); re-score; library copy / update-from-library; permissions.
4. Browser: Rules card, editor add/edit/remove an element, library copy.

## Phase 2 (after #582 merges; not in this PR)

Technical challenge stage per league type (Line / Maze / Simulation TC, its own rule set and number
of runs), Runs card in TC stages, Rules card on every Rescue stage, a judge screen for TC runs
generated from the rule set, migration of today's single typed TC score.
