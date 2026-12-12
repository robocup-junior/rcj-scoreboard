# Scoring graphs (design)

Lands [Shape 12](https://prehistoriq.com/robocup-junior/rcj-scoreboard/shapes/12) of Prehistoriq. Branch `feat/scoring-graphs`. Plan: [../plans/2026-12-12-scoring-graphs.md](../plans/2026-12-12-scoring-graphs.md). The mock-up the user and dbscoach saw is `prototypes/shape-12-scoring-graphs/` (outside the repo, throwaway).

## Intent

Code fixes how a team's score is built from reviews, interviews and ranking parts: a trimmed per-question average with a late penalty for documents, the same average for interviews, Weighted / Sum of points for the league's documents, and a hand-written Overall formula in Rescue and in Soccer. Any other rule needs a code change. The rule graph editor of #595 already lets an organizer wire scoring from inputs and operators. This change uses it for these scores, with only the node kinds they need, and **replaces** the fixed settings: no second way of computing stays.

## Must-haves and where they land

| # | Must-have | Where |
|---|---|---|
| 1 | Each document and interview has a small graph for how its reviewers' or interviewers' scores combine | `ScoringGraph` kind `document` / `interview`, chosen per document / interview (`Document.scoring_graph`, `Interview.scoring_graph`); node kinds `form`, `avg`, `trim`, `median` |
| 4 | Reuses the editor of #595, with only the node kinds these scores need | the editor moved to `core/rule_graph/` and serves both; node types carry `scopes`; the palette of a graph shows only its scope's types |
| 5 | The graphs replace today's fixed settings; bundled graphs compute today's formulas | `RankingSettings.documents_mode / normalize_to_best / overall` and `Document.ranking_weight` are gone, so are the old formulas; bundled graphs in `documents/graphs/bundled.py` |
| 7 | Site library with copies per tournament | `ScoringGraph.tournament` NULL = library; copies keep `source`; Update from library, Copy, Delete as for Rescue rule sets |
| 9 | The Overall graph has one node per part (document, interview, run stage); stages can be added or removed; unwired or missing parts are flagged | node `part`; the "League parts" card and the problem list (`overall.part_problems`) |
| 12 | Weight and normalization per part: none, to the maximum, to the best team or per group | node `weighted` (weights) and `normalize` (none / max / best); **per group: see decision 5** |
| 13 | Parameters for inputs the judges can make are nodes | node `penalty_percent` (the host's / late penalty percent of a hand-in), and `hand` (Soccer's hand-entered scores) |
| 14 | Connect forms to combining forms filled by different judges: aggregation nodes | node `form` (the judges' scores per rubric question) into `avg` / `trim` / `median` |

Must-haves 2, 3, 6, 8, 10 and 11 are removed from the shape (folded into the ones above).

## Decisions (mine, recorded; the first six are the mock-up's open questions with the defaults I was told to use)

1. **Judge form node.** One `form` node gives the whole rubric: output `scores` (every question's list of judges' scores, one wire type "Judges' scores") and `max` (the rubric total). Not one port per question, and not a node per question. *Deviation from "one port per rubric question":* a library graph must work for any rubric, and ports tied to question ids cannot. Per-question wiring (a different rule for one question) is not offered. A graph that needs it is a later change.
2. **A removed part is a note that counts 0**, not an error: its node stays, flagged, until taken out; the part values 0.
3. **Soccer's hand-entered scores** (sportsmanship, community, the interview override) are `hand` input nodes (`key`, `max`).
4. **Documents are one part each** in the Overall graphs (Rescue and Soccer). Interviews are one part ("Interviews"): the average of the counting interviews' shares of their rubric maximum, as today.
5. **Per-run / per-group normalization stays in the stage's ranking config** (Runs tab: `RescueRankingConfig`). The run stage part gives the stage's score as that config makes it (the mean of normalized runs 0..100; for "sum of runs", the share of the best team). The Overall `normalize` node has none, to the maximum and to the best team. "Per group" is therefore **not an Overall node mode**: it is a property of a stage's runs, and the part node's face says how its stage normalizes. Open item for the user (must-have 12 names it).
6. **Weights live in one `weighted` node**: percent (the check notes when wired parts do not add up to 100) or points (plain factors).
7. **Every number is exact**: the graphs evaluate with exact fractions. A document's score is rounded to 0.01 (half to even, as `Decimal.quantize` did); an Overall total is kept unrounded and shown to two decimals as before.
8. **No graph chosen = the bundled graph**, computed in memory; no row is written on a read. Choosing "Edit graph" makes the tournament's copy and links it.
9. **Overall graphs are per league and have no site-library row.** The parts differ per league (its stages, documents), so the bundled Overall graph is *built from the league's parts* (`overall.default_graph`) and saved as the league's own `ScoringGraph(kind=overall)` when edited. "Reset to the bundled graph" is the Update-from-library of an Overall graph. *Deviation from "site library for every graph":* only document and interview graphs have library rows. Open item.
10. **A part with no value counts 0 and flags the team incomplete**, as today ("no scored document", "no runs in ...", "no interview score", "no gameplay place"); the graph does not know "incomplete", the part provider does.
11. **Graph choice is on the document and the interview**, not on their types/templates: a document made from a type starts with no graph (the bundled one).
12. **Old data is not converted** (nothing is deployed): the migrations are folded into `0001_initial`, local demos are rebuilt.
13. **Parity is a one-off proof, not a test** (user decision on #595): before the old code is removed, a script compares the old functions with the bundled graphs over generated data; its result goes into the PR body; then the old code and the script go. The tests keep literal, hand-computed scores for each bundled graph plus a load + check smoke test.
14. **Not built**: the prototype's "Try other settings" shortcut panel and its league-changes simulator; the real "League parts" card and "Try these changes" table replace them.

## Node kinds

Link types: `number`, `yesno` (as in the rule graph) and new **`scores`** (the judges' scores: per question, a list of numbers). Port shape `row` (a column of numbers, one per rubric question) is the existing mechanism.

A node type lists the **scopes** it may be used in. Scopes are the graph's `league` key: Rescue judging uses `line`, `maze`, `simulation`; scoring graphs use `document`, `interview`, `overall`. The existing types keep their scopes (judging); `number add subtract multiply divide min max round sum` are also in the three scoring scopes. A node whose type is not in the graph's scope is a check error (`wrong-scope`), so the palette and the check agree.

| type | scopes | group | ports | settings | what it does |
|---|---|---|---|---|---|
| `form` | document, interview | Input | out `scores` (scores), out `max` (number) | none | the rubric as the judges filled it in |
| `penalty_percent` | document | Input | out `percent` | none | the team's penalty percent (late hand-in, or set by the host); 0 without a hand-in |
| `avg` | document, interview | Combine judges | in `scores` 1..1 (scores); out `value` (number, row) | none | per question the plain average of the judges' scores, at most the question's top |
| `trim` | same | Combine judges | as `avg` | `drop` (int ≥ 1, default 1), `from` (int ≥ 1, default 5) | per question the average without the `drop` highest and lowest, when there are at least `from` judges and more than `2 * drop`; else the plain average. Today: drop 1, from 5 |
| `median` | same | Combine judges | as `avg` | none | per question the median |
| `penalty` | document | Numbers | in `score`, in `percent`; out `result` | none | `score * (100 - percent) / 100` |
| `part` | overall | Input | out `score`, out `max` | `part` (the part's key), `unit` | the final score of one part of the league: a document, the interviews, a run stage, a Technical Challenge, the Soccer gameplay place; `max` is its rubric maximum where it has one, else 0 |
| `hand` | overall | Input | out `value` | `key`, `max` | a score the organizer types in per team (Soccer) |
| `allstages` | overall | Input | out `score` | `combine`: average / sum | the average or sum of the score of every run stage the league has |
| `normalize` | overall | Overall | in `value` 1..1, in `maximum` 0..1; out `normalized` | `mode`: none / max / best; `maximum` (number); `to` (number) | none: the value; max: `value / maximum * to` (the wired maximum, else the setting); best: `value / best team's value * to`; 0 when the divisor is 0 |
| `places` | overall | Overall | in `place`; out `points` | `top` ("30, 27, 25"), `base` (28) | Soccer's Table 1: the listed points for the first places, then `max(0, base - place)`; no place: 0 |
| `weighted` | overall | Overall | in `in.<key>` 0..1 per entry; out `total` | `mode`: percent / points; `entries`: rows `{key, label, weight}` | percent: the sum of `weight / 100 * value`; points: the sum of `weight * value` |
| `result` | all three | Final | in `score` 1..1 | none | the number the team gets; exactly one |

`final` (rescue) stays the Final of judging graphs; `result` is the Final of scoring graphs. Wiring a column (the per-question values) into `result` is the existing `column-at-final` error.

## Engine

`core.rule_graph.evaluate.evaluate_scores(graph, runs, *, strict=False) -> {team key: Fraction}`. `runs` is `{team key: {input node id: value}}`: the values of the input nodes of one team, produced by the domain's providers:

- `form`: `{"questions": [{"ratings": [Fraction, ...], "top": Fraction}, ...], "max": Fraction}`
- `penalty_percent`: `Fraction` (0 to 100)
- `part`: `{"score": Fraction | None, "max": Fraction | None}`; `hand`: `Fraction | None`; `allstages`: `Fraction | None`
- `None` reads as 0 everywhere (as an unrecorded time does in judging).

All teams are evaluated together, node by node, because `normalize` in mode `best` compares a team with the others. The existing exact-fraction machinery (Kahn order, columns, `_lift`, size limits) is reused. `core.rule_graph.dryrun.problems` dry-runs a scoring graph on synthetic runs (strict).

## Domain (`documents/graphs/`)

| module | holds |
|---|---|
| `bundled.py` | the graphs as builder functions and `LIBRARY` (the library rows: name, kind, year, notes, definition); `default_definition(kind)`; `overall_graph(sport, parts, weights=None)` |
| `library.py` | library rows, `load_bundled`, `copy_one`, `copy_to_tournament`, `copy_in_library`, `update_from_library`, `used_by`, `free_name` (as `rescue/rules/library.py`) |
| `rubric.py` | `RubricInput` of a document or an interview: each team's judges' scores and penalty; `scores(item)` = `{team_id: {"score", "reviewed", "max_points"}}` through the graph; the preview of a draft graph |
| `overall.py` | the league's parts (`Part`), their values per team, the graph of a league (its own or the bundled one), `compute`, `sync_parts` (add unwired nodes for new parts), `part_problems` (not counted, removed) |
| `views.py`, `urls.py` | the Scoring graphs pages and the editor |

`documents.scoring.compute_document_scores` and `interviews.scoring.compute_interview_scores` keep their signatures and their result shape; `rescue.ranking_overall.compute_overall` and `soccer.results.award_ranking.award_ranking` keep their rows, their incomplete flags and their ranking order; only their totals now come from the graph.

## The bundled graphs

- **Document · trimmed average per question, late penalty** (the default): `form.scores -> trim(drop 1, from 5) -> sum -> min(form.max) -> penalty(percent from penalty_percent) -> result`.
- **Document · plain average, late penalty**: the same with `avg`. **Document · drop highest and lowest, always**: `trim` with from 3.
- **Interview · trimmed average per question** (the default): `form.scores -> trim -> sum -> min(form.max) -> result`.
- **Rescue Overall** (built per league): one `part` per run stage, Technical Challenge, document and (when it counts or has a weight) the interviews; documents and interviews through `normalize(max, to 100)`; one `weighted` (percent). Today's defaults: the first run stage 80, the documents together 20 (equal shares), the rest 0.
- **Soccer Overall** (built per league): `part` gameplay place -> `places`; documents -> `normalize(max)` -> `weighted` (percent, equal) -> `normalize(max 100, to 13)`; the interview part -> `normalize(max 100, to 5)`; `hand` sportsmanship (3) and community (5); one `weighted` (points, factors 1) -> `result`.

## Tests

Per the repo rules: each rule once, at the lowest level. Engine node kinds: pure tests with literal hand-computed numbers. Each bundled graph: a few literal scores (arithmetic in a comment) and a load + check test. Library, editor and pages: one view test each; the browser test only for what JS adds (adding a node and saving). The old-vs-graph comparison is a one-off script whose result is in the PR body; no oracle of the old formulas stays in the tests.

## Open items for the user

- "Per group" normalization (decision 5) and no Overall rows in the site library (decision 9).
- Existing tournaments keep no graph row: they score with the bundled graphs until someone edits one.
