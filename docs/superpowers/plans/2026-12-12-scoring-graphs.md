# Scoring graphs (plan)

Spec: [../specs/2026-12-12-scoring-graphs.md](../specs/2026-12-12-scoring-graphs.md).

1. **Foundation (done):** `rescue/rules/graph` -> `core/rule_graph`, editor hooks, `ScoringGraph` model.
2. **First build (done, being reshaped):** node kinds, evaluator, per-document and Overall graphs, library and editor pages, cutover of the old formulas. Its parity run (0 mismatches) is superseded by step 5.
3. **Rework to one graph per league** (user's decision): engine (per-part `form` with per-question ports, `part_score`, `mean`, `round` decimals), domain (one league graph, adoption of library graphs), pages (Scoring graph tab on the Ranking pages, one site library tagged with league kinds, no graph UI on document and interview pages), Overall summary collapsible, other tabs plain.
4. **Tests:** pinned literal scores for each bundled graph, adoption, tab and library views, one browser test.
5. **Parity again** on the reworked graphs against `origin/main`'s old functions (one-off, outside the repo); numbers go into the PR body.
6. **Review, demo, CI, draft PR.**
