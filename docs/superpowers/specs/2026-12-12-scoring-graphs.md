# Scoring graphs (design)

Lands [Shape 12](https://prehistoriq.com/robocup-junior/rcj-scoreboard/shapes/12) of Prehistoriq. Branch `feat/scoring-graphs`. Plan: [../plans/2026-12-12-scoring-graphs.md](../plans/2026-12-12-scoring-graphs.md). The mock-up the user and dbscoach saw is `prototypes/shape-12-scoring-graphs/` (outside the repo, throwaway); the layout below follows the user's later feedback and wins over it.

## Intent

Code fixed how a team's score is built from reviews, interviews and ranking parts: a trimmed per-question average with a late penalty for documents, the same average for interviews, Weighted / Sum of points for a league's documents, and a hand-written Overall formula in Rescue and in Soccer. Any other rule needed a code change. Now **one graph per league** says how every source of scores becomes the ranking score. It is edited with the rule graph editor of #595, with only the node kinds these scores need, in one place: the **Scoring graph tab of the league's Ranking page**. The fixed settings are gone; no second way of computing stays.

## Layout (user's decision, 2026-12-12)

- One graph per league (`RankingSettings.scoring_graph`, a `ScoringGraph` row of the tournament). It is edited only on the **Scoring graph** tab of the Rescue and the Soccer Ranking page. There are no graph pickers or "Edit graph" buttons on document or interview pages, and no tournament list page of graphs.
- Every source that yields scores is a node of that graph: each document and each interview (its judges' form and its penalty), each run stage, the Technical Challenge, the Soccer gameplay place, typed-in scores. The host builds intermediate scores from them up to the final score.
- **Overall tab**: a short summary of how the overall score is made, expandable (`<details>`) to the detailed description (parts, status, weights, normalization, problems), and a link to the Scoring graph tab. Only there. Every other tab (Runs, Matches, Documents, Interviews) shows the plain results of its category and nothing about the graph.
- **Site library**: one library (site admin page) holding several ranking graphs, each tagged with the catalog league it belongs to (`ScoringGraph.league_kind`, a `core.league_catalog` key such as `rescue_line` or `soccer_infrared`). A league with no graph of its own is scored with the bundled graph of its sport (in memory). A library row never scores a league until it is chosen for it: the league's tab copies it into the league ("Start from another library graph"), adapted to its parts. "Update from library" resets a league's graph to the library graph it was copied from.

## Must-haves and where they land

| # | Must-have | Where |
|---|---|---|
| 1 | A graph for how reviewers' or interviewers' scores combine | per document / interview: `assessed` -> `avg` / `trim` / `median` chains inside the league graph |
| 4 | Reuses the editor of #595 with only the node kinds these scores need | editor moved to `core/rule_graph/`; node types carry `scopes`; the palette shows the scope's types |
| 5 | Graphs replace today's fixed settings; bundled graphs compute today's formulas | old settings and code deleted; `documents/graphs/bundled.py`; one-off parity proof (PR body) |
| 7 | Site library with copies per tournament | one site library, rows tagged with a league kind; a league's graph is its copy |
| 9 | One node per part; stages can come and go; unwired or missing parts flagged | node `competition` / `assessed` per part, the "League parts" card, `part_problems` |
| 12 | Weight and normalization per part: none, to the maximum, to the best team or per group | nodes `weighted`, `normalize`. **Per group: see decision 5** |
| 13 | Judges' inputs as nodes | `assessed` (incl. the on-time factor), `hand` |
| 14 | Forms into aggregation nodes | `assessed` into `avg` / `trim` / `median` |

## Decisions

1. **Judge form node (now `assessed`, decision 15): one port per rubric question, plus the whole rubric** (user, reverses my earlier default). An `assessed` node belongs to one document or interview (`settings.part`). Ports: `scores` (the whole rubric: one row of judges' scores per question), `max` (the rubric total) and one port `q.<key>` per rubric question (a one-question rubric, so a single question can get its own rule). The bundled graphs use `scores`, so they stay small and fit any rubric. The question list lives in the node (`settings.questions`: `key`, `label`, `top`, kept in step with the rubric by "Add the missing parts").
2. **A question added to or removed from a rubric** is handled like a part: a question the node lacks is a note ("not in the graph"; "Add the missing parts" adds its port, unwired); a question the rubric no longer has keeps its port (links stay valid), gives no scores, counts 0 and is a flagged note until the host takes it out.
3. **A removed part counts 0 and is flagged**, not an error: its nodes stay until taken out.
4. **Documents and interviews are one part each** (user). The bundled graphs wire the interviews into a Mean node, which is today's rule (the average of the counting interviews' shares); a host can wire them separately. Typed-in scores are `hand` nodes.
5. **Per-run / per-group normalization stays in the stage's ranking config** (Runs tab). The run stage part gives the stage's score as that config makes it. `normalize` offers none, to the maximum, to the best team. "Per group" is not an Overall mode: it is a property of a stage's runs. **The user decided (2026-12-13): it stays as built**, in the stage settings and not as an Overall option; must-have 12 is met for "none, to the maximum, to the best team" in the Overall graph and "per group" on the stage.
6. **Weights live in one `weighted` node**: percent (the check notes when wired parts do not add up to 100) or points (plain factors).
7. **Exact numbers**: graphs evaluate with exact fractions. Today's roundings are explicit `Round` nodes (decimals, half to even) in the bundled graphs: a document's or interview's points to 0.01, the interviews' average share to 0.01, Soccer's interview points to 0.01. An Overall total is not rounded.
8. **No graph chosen = the bundled graph** of the league's kind, built in memory from the league's parts; no row is written on a read. The first edit saves the league's copy. Library rows never score a league that did not choose one (changing, creating or deleting a library row rescores nobody); the evaluation fallback after a broken graph is the same bundled graph.
   - **"All run stages"** (`allstages`) averages (or sums) the main competition's run stages only, never the Technical Challenge. A run stage wired through it counts on the League parts card (its row selects the node), a team without a run in such a stage is flagged incomplete like for the per-stage node, and "Add the missing parts" adds nothing for a stage it covers.
9. **Library rows are tagged with a catalog league; one library for all.** A library graph is written for a typical league of its kind: its part nodes use role keys (`run#1`, `challenge#1`, `document#1`.., `interview#1`.., `gameplay`). Starting a league from it ("adopting") rebinds the roles to the league's real parts in order, deletes the chains of roles the league has no part for (and what only they fed), and adds unwired chains for league parts the graph lacks; question lists are read from the rubrics.
10. **Interviews are one part each**; a league with no counting interview has none, and Soccer's typed-in interview score then stands alone (the Soccer graph's If picks the typed-in score when one was typed, else the computed interview points; without an interview chain the If goes and the typed-in score feeds its weight itself).
11. **Old data is not converted** (nothing deployed): migrations are folded into `0001_initial`, local demos are rebuilt.
12. **Parity is a one-off proof, not a test**: before deleting the old code (`origin/main` still has it) the bundled graphs were compared with the old functions over generated data; the result is in the PR body. The tests keep literal hand-computed scores for each bundled graph plus a load + check test.
13. **Not built**: the prototype's "Try other settings" panel and league-changes simulator; the League parts card and "Try these changes" replace them.

## Node kinds

Link types: `number`, `yesno` and **`scores`** (the judges' scores: per question, a list of numbers). A column (`row` shape) is one number per rubric question.

Graph scope is `graph["league"] == "ranking"`; a node type lists the scopes it may be used in (`line`, `maze`, `simulation` for Rescue judging, `ranking` for scoring graphs). `number add subtract multiply divide min max round sum` are in both. A node outside the graph's scope is the check error `wrong-scope`.

| type | ports | settings | what it does |
|---|---|---|---|
| `assessed` | out `scores` (scores, "all questions"), out `max` (number, "maximum"), out `factor` (number, "on-time factor"), out `q.<key>` (scores) per question, folded on the canvas | `part` (`document:<pk>` / `interview:<pk>`, picked by name), `questions` rows `{key, label, top}` (filled by the server from the picked rubric, not typed) | one document or interview as its judges filled it in, for the team: the judges' scores per question, the rubric total, and the document's late factor `(100 - penalty %) / 100` (1 for an interview and for an on-time document) |
| `avg` / `median` | in `scores` 1..1; out `value` (number, row) | none | per question the plain average / median of the judges' scores, at most the question's top |
| `trim` | same | `drop` (>= 1), `from` (>= 1) | per question the average without the `drop` highest and lowest when there are at least `from` judges (and more than `2 * drop`), else the plain average. Today: drop 1, from 5 |
| `part_score` | in `value` 1..1; out `score` | none | passes its input on; marks it as *the score of the document or interview* it follows (the one `assessed` node upstream; exactly one, else a check error), the number the Documents and Interviews pages and the review pages show |
| `competition` | out `score`, out `max` | `part` (`stage:<pk>` or `gameplay`, picked by name) | the final score of a run stage, the Technical Challenge or the Soccer gameplay place; `max` is 0 |
| `hand` | no input; out `value`, out `typed` (yes / no) | `key`, `max` | a score typed in per team (0 when none) and whether one was typed; an If on `typed` picks between it and a computed number |
| `allstages` | out `score` | `combine` | the average or sum of every run stage's score |
| `mean` | in `terms` 1..*; out `out` | none | the average of the wired numbers |
| `round` | in `in`; out `out` | `decimals` (0 to 6, default 0), `mode` (`up` default, or `even`) | rounds; the bundled graphs use `even` at 2 decimals |
| `normalize` | in `value`, in `maximum` 0..1; out `normalized` | `mode` none / max / best, `maximum`, `to` | none: the value; max: `value / maximum * to` (wired maximum, else the setting); best: `value / best team's value * to`; 0 when the divisor is 0 |
| `places` | in `place`; out `points` | `top`, `base` | Soccer's Table 1 |
| `weighted` | in `in.<key>` 0..1 per entry; out `total` | `mode`, `entries` | percent: `sum(weight / 100 * value)`; points: `sum(weight * value)` |
| `result` | in `score` 1..1 | none | the ranking score; exactly one |

`final` (Rescue judging) is unchanged. `number add subtract multiply divide min max sum` are as in the rule graph.

## Engine

`core.rule_graph.evaluate.evaluate_scores(graph, runs, *, strict=False, node_outputs=None) -> {team key: Fraction}`. `runs` is `{team key: {input node id: value}}`:

- `assessed`: `{"factor": Fraction, "questions": [{"key": str, "ratings": [Fraction, ...], "top": Fraction}, ...], "max": Fraction}` (rubric order; a port `q.<key>` for a key not in `questions` is an empty question)
- `competition`: `{"score": Fraction | None, "max": Fraction | None}`; `hand`: `Fraction | None`; `allstages`: `Fraction | None`. `None` is 0.

All teams are evaluated together (Normalize to the best team compares them). `node_outputs` pins and returns node values (used for gameplay overrides, the review breakdown and `part_score`).

## Domain (`documents/graphs/`)

| module | holds |
|---|---|
| `bundled.py` | graph builders; `LIBRARY` (one row per selectable catalog league: name, `league_kind`, year, definition with role keys); `default_definition(league_kind_or_type)`; `chain_for(...)` the node chain of a document or an interview |
| `adopt.py` | `adopt(definition, league)`: rebind roles (a template role to the league's one document made from that template), delete chains without a part, add chains for new parts, read rubric questions |
| `templates.py` | The site editor's pick list of site templates (`document#<uid>`) and the notes for nodes that name no template, or a template the league has no single document of (Round 4) |
| `parts.py` (or in `overall.py`) | the league's parts (`document:<pk>`, `interview:<pk>`, `stage:<pk>`, `gameplay`), their values per team, the missing flags |
| `rubric.py` | `scores_for_document(document)`, `scores_for_interview(interview)`, `breakdowns(document)` as today (same result shapes), now read from the league graph's `part_score` nodes |
| `overall.py` | the league's graph (`graph_of`), `evaluate(league)` totals and incomplete flags, `sync_parts`, `part_problems` (not counted, removed part, question added or removed), `part_status`, `part_weights` |
| `library.py` | the library, `load_bundled`, `copy_to_league`, `update_from_library`, `ensure_graph(league)` |
| `tab.py`, `views.py`, `urls.py` | the Scoring graph tab (editor of one league's graph, "Try these changes", League parts card, Start from a library graph / Update from library) and the site library pages |

The bundled graphs (document chain: `assessed.scores -> trim(drop 1, from 5) -> sum -> min(assessed.max) -> multiply(assessed.factor), named "Late penalty" -> round(2, even) -> part_score -> normalize(max = assessed.max, to 100)`; interview chain: the same without the late-penalty multiply): Rescue: documents' normalized values into a `mean`, interviews' into a `mean` then `round(2, even)`, run stages and the Challenge straight, all into one percent `weighted` (today's defaults: the first run stage 80, the documents 20, the rest 0) -> `result`. Soccer: `competition gameplay -> places`; documents' mean -> `normalize(max 100, to 13)`; interviews' mean -> `round(2)` -> `normalize(max 100, to 5)` -> `round(2)` feeding a `hand` interview's `else`; `hand` sportsmanship (3) and community (5); one points `weighted` (factors 1) -> `result`.

## Round 3: the nodes (user, 2026-12-12, after seeing the demo)

The user's points, with what was built. Each point was checked against the Shape 12 must-haves: none contradicts one. Must-have 9 (one node per part) is met better than before: one `assessed` node *is* the part. Must-have 13 (the judges' parameters as nodes) is met by the `assessed` node's outputs, among them the late factor.

15. **One general input node for documents and interviews: `assessed`.** The host picks what it stands for from a searchable pick list in its pop-up (the standard picklist; grouped Documents / Interviews; names, never ids). A stored pick whose item no longer exists still shows, as "(removed from the league)", and is flagged; nothing is cleared silently. `judges' form` (`form`) is gone.
16. **The node fills itself from the pick.** On Apply the server sets the node's rubric questions (`questions`), and its name (when it still had the previous pick's name or none), from the picked document or interview: the question ports, the maximum and the summary line (`6 questions · max 30`) follow. The question list is no longer typed by hand. When the pick changes, wires on question ports that the new rubric does not have are dropped (question keys of two rubrics are unrelated), and the pop-up's reply says how many.
17. **The late penalty is an output of the item, not a node.** `assessed` has `factor`: `(100 - penalty %) / 100` as an exact fraction (1 for an interview and for an on-time document). The bundled chain multiplies the capped sum by it with a plain Multiply node named "Late penalty" (`score x (100 - percent) / 100` is the same exact fraction). `penalty_percent` and `penalty` are removed: two node kinds fewer. Alternatives not taken: a "score after penalty" output (a through-port; the item would need an input from its own downstream, which is a loop) and baking combine, sum, cap and penalty into the item (a UX reviewer's idea; it would hide how reviewers' scores combine, which is must-have 1 and 14).
18. **Port naming.** `all questions`, `maximum`, `on-time factor` (not "late factor": that reads as the size of the penalty; its tooltip says that it is 1 when handed in on time, else (100 minus the late penalty %) / 100, and where the percent comes from: the team's late penalty on that document, set on the document or by the host on the hand-in; no number is quoted, so it cannot read as a constant of the graph) and then one port per question. The cardinality marks `1..1` / `0..1` / `1..*` are gone from node faces (an optional port says "optional", a many-port "several").
19. **Question ports are folded** on the card: `Questions (n) >` row; a question port with a wire is always shown; the open/closed state is kept in the node (not in the content hash). A question label is the rubric's own text, cut to about 20 characters on the card with the full text in the tooltip.
20. **`part_score` has no setting**: it is the score of the one `assessed` node upstream of it. No id anywhere in the graph is typed or shown.
21. **`competition`** (was `part`): the stage, the Technical Challenge or the gameplay place, picked by name; its `unit` is derived (a place for the gameplay). It stays a separate node from `assessed`. `allstages` stays as it is (UX reviewer: make it a choice of `competition`; not done, it is a bigger change for little gain).
22. **Weighted** labels each port with its weight (`Documents · 20 %`), and its face shows the total (`= 100 %`). "Add the missing parts" and the League parts card use "counts", "in the graph, weight 0" and "missing from the graph"; each row selects its node.
23. **Node face**: the title is the picked name; the type line is "Document" or "Interview"; the summary line is `6 questions · max 30`.

24. **The late penalty is never a constant in the graph.** It is read live from the team's hand-in (`Submission.penalty_percent`: the document's late penalty when the team handed in late, or what the host set on the hand-in) on every evaluation; a test changes it and sees the score follow.
25. **The Scoring graph tab is a list** (user): one row per league of the sport (also with one league): full name, its graph (library source, unchanged or changed), its check state, Edit. Edit opens the editor at its own URL with a breadcrumb back to the list and the full league name as heading.

### UX review (ui-ux-designer, from screenshots of the demo's Rescue and Soccer graphs)

Main points and what was taken: free-text ids on faces and fields are the worst problem (taken: points 15, 20, 21); the item node should pick by name with a grouped list (taken); keep question wires by key when the pick changes is wrong (taken: drop and say so); "late factor" reads wrongly (taken: on-time factor); fold the question ports (taken); cardinality marks are noise (taken); weights on ports (taken); status wording of the parts card (taken). Not taken: baking the chain into one `points` output (see 17), dropping Round (parity needs the explicit 2-decimal rounding), a `points`-output instead of `part_score` (same loop reason as 17; `part_score` stays but is now derived), column captions on the canvas and titles-only drawing below 50 % zoom (a canvas feature, listed as open), merging `allstages` into `competition` (21).

## Round 4: a site graph names its documents by template (user, after seeing the site library)

26. **Before.** A site graph (no tournament, no league) has no document of its own to point at, so its `assessed` node's `part` was free text in the pop-up: the bundled graphs hold the position roles `document#1`..`#3`, `interview#1` ("the league's n-th counting document"), and a site admin had to type such a role by hand. A league's graph names its parts by pk (`document:<pk>`); `documents.graphs.adopt` rebound roles to them in order. Interviews worked the same way (`interview#1`, `interview:<pk>`).
27. **A stable template id.** `DocumentType.uid` and `InterviewTemplate.uid`: a UUID, not editable, never shown. A new template gets one; a copy in the library ("Copy of ...") gets its own; a tournament copy keeps its source's (`copy_to_tournament`, the tournament copy of `core.setup`), so a document made from the copy reaches the template through its type (`document.type.uid`) even after the library template is deleted. The shipped `documents/library/rcj-templates.json` carries one fixed `uid` per template (uuid5 of name, year and audience, so every install shares them). The library file carries `uid` (optional; an older file without it still imports). Import and the shipped set match by `uid` first, then by (name, year, audience); a match is updated and keeps the `uid` it has (a stored id never changes). Site `uid`s are unique (partial unique index); folded into the initial migrations, with a one-off for the demo DB.
28. **A pick list in the site editor.** On a site graph the `assessed` node's pop-up offers the site library's document templates, then interview templates (those for the graph's sport or for everyone, name and year shown, uid hidden), then the positions (`Document 1`..`3`, `Interview 1`, "whichever the league has"). The node stores `document#<uid>` / `interview#<uid>`; a position stays valid. A stored pick the list lacks (hand-typed text, a deleted template) shows first and is flagged in the problem list; nothing is cleared. Picking a template renames the node after it (when the name was empty, a placeholder like "Document 1" or the previous template's name); when a league adopts the graph, the chain's placeholder names ("Document 1 in %") follow the league's document.
29. **Matching, unlinked nodes.** When a league's graph is made from a site graph (adopt, copy, default, update from library) a template node binds to the league's document (or interview) made from that template when exactly one exists and it counts toward the ranking. Otherwise (none, several counting or not, one that does not count, or two nodes naming the same template) the node and its chain **stay in the league graph, unlinked** (`part` keeps `document#<uid>`, never a guess). Each unlinked node shows a red error on its face and in the Problems list, naming the template and the documents concerned and saying what to do ("add one from that template, or delete the node"). The error is non-blocking (`Problem.blocking = False`): it never stops a Save, "Try these changes" or the ranking. **An unlinked node adds 0 points**: its inputs are empty, so its chain gives 0 for every team (a document in a Mean of documents counts as 0 %); it flags no team incomplete. **Linking happens when the graph is read**: the league's graph (scoring, the editor, the list) is resolved against its documents every time (`adopt.link_templates`), so a document made later is found with no step; the stored row is rewritten by the next Save. Deleting the node in the editor removes the error for good (a read never re-adds it); "Update from library" brings it back, unlinked again if the document still does not exist. A league document no node took joins as an unwired chain, as before; position nodes take the parts that no template node took.
30. **Hand-filled site graphs.** `document#1` positions keep working unchanged. Hand-typed names are moved to `document#<uid>` by a one-off where exactly one template of the graph's sport (or for everyone) has that name; other text stays and is flagged on the site graph.

31. **No League parts card** (user, later): the card listing each part's status is gone from a league's graph page; the Problems list (with the same notes) and "Add the missing parts" stay.

32. **Update from library gives the library graph, nothing else** (user). Adoption used to do more than bind: it renamed every chain's node ids and labels to the league's part names, removed the chains of roles the league has no part for (and the weights entries only they fed), added an unwired chain for each league document no node took, and re-read each node's questions. Now a library graph reaches a league through `adopt.bind`: each node naming a role or template gets its `part` (and the question list read from that rubric) and nothing else changes: no node added, removed or renamed, no link, setting or position touched. One rule for every way a library graph reaches a league: Start from, Update from library, the first copy, and every read of the league's stored graph (so a document made later links by itself). A role the league has no part for stays; its node is unlinked: it shows "None", the non-blocking error and adds 0 points (a Mean over several documents then counts it as 0 %: delete the node, or add the document). The bundled graph of a league with no library row of its kind, and the in-memory default of a league with no graph of its own, are still *fitted* to the league (`adopt.adopt`: roles with no part go with their chains, missing parts get an unwired chain): that is today's formulas for the league as it is, not a copy of a library graph.
33. **"None" in every source pick list** (user): the pick list of a document or interview node and of a competition node starts with None (also on a site graph). A node that names a role or template the league has no part for shows None selected and keeps the role, so Apply keeps it waiting; picking None on purpose stores an empty pick. Both give the same error ("not linked to anything in this league", non-blocking) and add 0 points.
34. **The typed-in score has no input** (user): it is an input node with two outputs, `score` (0 when none typed) and `typed in` (yes / no). A link into it is refused on Save (check code `typed-in-input`), the palette has no such port, and a stored graph that has one (the old "when none typed" input) is upgraded when read: an If node (`<name>_pick`) is added that takes the typed-in score when one was typed and the wired number otherwise, which scores the same; the editor says so in a note and the row is rewritten by the next Save. `If` joined the node kinds of the scoring graphs for this.

## Tests

Per AGENTS.md: engine node kinds, pure, literal hand-computed numbers; each bundled graph: a few literal scores and load + check + dry-run; adoption (rebind, delete, add), part problems, library and tab pages as view tests; one browser test. The old-vs-graph comparison is a one-off outside the repo; its result is in the PR body.

## Open items for the user

- "Per group" normalization: decided, see decision 5.
- A league whose catalog kind has library rows can start from any of them on its tab ("Start from another library graph"); none is picked for it.
- Existing tournaments keep no graph row until someone edits; they score with the bundled graph.
