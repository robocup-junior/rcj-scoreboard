# Scoring graphs (plan)

Spec: [../specs/2026-12-12-scoring-graphs.md](../specs/2026-12-12-scoring-graphs.md).

## Slices

0. **Foundation (done first, one commit):** `rescue/rules/graph` -> `core/rule_graph`; the editor view and pop-ups (`editor_views`, `editor_forms`) and their templates (`templates/rule_graph/`) moved there with hooks (`scope_of`, `problems_of`, `used_by_names`, `try_it`, ...); Rescue keeps a thin `RescueEditorMixin`. `ScoringGraph` model and the three foreign keys, folded into the initial migrations.
1. **Engine** (`core/rule_graph`): scopes, the node kinds of the spec, `evaluate_scores`, check, fields, summary, dry run, with pinned tests.
2. **Domain, part A** (`documents/graphs/bundled.py`, `rubric.py`, `overall.py`): bundled graphs, providers, graph-based `compute_*` under new names; the one-off parity script over the old code.
3. **Pages** (`documents/graphs/library.py`, `views.py`, urls, templates): site library page, tournament Scoring graphs page, the editor with "Try these changes" and (Overall) the League parts card, the graph pickers on the document and interview pages.
4. **Cutover:** the callers use the graph functions; the old formulas, the old settings (model fields, Ranking page forms), their tests and the parity script go; the migrations are folded again; the Ranking pages show the graph card.
5. **Review, demo, CI, PR.**
