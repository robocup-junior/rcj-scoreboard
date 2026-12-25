# Keeping the default test run short

The goal: the default pytest run (`-m 'not sweep'`) takes about 4 minutes on an ordinary
8-core PC. This is a rough estimate, and nothing measures it. Stefan watches it and opens a new
reduction pull request when the run grows.

## New tests follow the same rules

Before a pull request is finished, its new tests go through the same steps as a reduction, so
the default run does not grow back:

1. Fold each new test into the existing test of the same behaviour: a new facet in its scenario
   (`tests/facets.py`: write a `facet_*` function, the scenario of the module or class runs it),
   a new case in its parametrize, or a new check in a test that already builds the same world
   (`tests/world.py`). `tests/helpers.py` has the everyday steps: `url`, `change`, `signed_in`,
   `make_caller`, `post_json`, `at`, `forms` and `tags`.
2. Keep a new test file only for a behaviour no existing test builds a world for.
3. Mark a new test `sweep` when its lines are already covered by the default run and it only
   adds a case: an exhaustive variant, a forged input, a migration.
4. Delete what the repo `AGENTS.md` § Tests in a feature PR forbids, and checks the pull request
   makes redundant.
5. A new browser test only for what a view test cannot see, as a stage in the flow test of its
   page when one exists.

## The rule for a reduction

A reduction loses **at most 1 point** of default-run line coverage (`core soccer rescue
documents inspection interviews`). It moves tests to the nightly `sweep` tier instead of
deleting them: mark them `@pytest.mark.sweep` and they still run every night.

## Accepted trade-offs

By decision, these guard tests run nightly in the `sweep` tier, not in the default run: login
bypass, unlogged writes, unaudited models and audit migrations. A change that breaks one can merge
before a test sees it.

The audit guard (`tests/audit_guard.py`) also does not see bulk writes made while a module world
is built.

## How to cut a suite

`scripts/test_cost.py` does the measuring, picking and marking:

```sh
uv run python scripts/test_cost.py measure          # per-test time and coverage
uv run python scripts/test_cost.py rank > test-results/cost/picks.tsv
# read picks.tsv and delete the lines whose test should stay
uv run python scripts/test_cost.py mark test-results/cost/picks.tsv
```

`rank` covers the pytest suite only and stops at the 1-point limit. It also lists tests that save
almost no time: `--seconds N` stops once N test seconds are saved. It sees lines, not rules:
keep a test that alone checks a rule, and keep the view tests that browser tests rely on
(`--keep`). The browser tests have no sweep tier.

### pytest: what #799 did, in order

1. Build the root fixtures' rows (tournament, league, stage) once per test module, and stop the
   audit layer rescanning signal receivers for each entry.
2. Move the shards of the forged-editor test and every migration test to the sweeps.
3. Merge tests that build the same world into one test per scenario (`tests/world.py`:
   `module_world`), shrink near-copy parameters, and delete tests the access matrix already
   covers, "page renders" tests and wording tests. Put the shared facet helper in
   `tests/facets.py`.
4. Make the heaviest scenarios cheaper: smaller worlds, service or form calls where the rule is
   not in the template, fewer page loads.
5. Speed up production code a profile points at: one query per request for the caller's
   tournament links, fewer audit reads, one `INSERT` for a bulk change.
6. Drop very small rules, only with the maintainer's agreement, and list them in the pull
   request.
7. Split the longest tests, so no single test sets the length of the run, and fix slow parts of
   `conftest.py`.
8. Only then move tests whose lines the default run already covers to the sweeps, cheapest loss
   per second first. Stop when a move costs coverage for only a few seconds.
9. Remove tooling the shorter run no longer needs (the impact test selection).

### Browser tests: what #807 did, in order

1. Lower the fixed cost of each test: build the database from the models (`--no-migrations`),
   delete the written rows instead of flushing, wait for the page's own requests instead of
   `networkidle`.
2. Run on several xdist workers.
3. Record a trace only when asked (`BROWSER_TRACE=1`).
4. Merge tests that open the same page into one test per flow, replace fixed sleeps with waits
   on the condition, and delete what a view test or a kept widget test covers.
5. Keep the managed Python in the uv cache volume.
6. Cut a second round of small features and restated rules.
7. Have a reviewer read the covering test named for every deleted check, and restore the checks
   nothing else covers.

A browser test stays only for what a view test cannot see: JavaScript, focus and layout.
