# Test time budget

Each suite has **4 minutes** on the reference machine, an average PC: 8 cores, 16 threads,
16 GB (Steam Hardware Survey, November 2026). The suites are the default pytest run
(`-m 'not sweep'`) and the browser tests (`scripts/browser-tests.sh`).

The nightly `ci` run on `main` and the full `ci-local` run on `rcjserver` call
`scripts/suite-budget.sh`, which warns when a suite's time, converted to the reference, passes
4 minutes. It never fails a run. Nobody has to time a run on their own computer. When the
warning appears, cut the suite in a pull request of its own.

## Machine factors

Each shared machine has one factor for both suites: reference time divided by its time. The
warning compares `seconds × factor` with 240. The factors are in `scripts/suite-budget.sh`.

| Machine | Factor | Source |
|---|---|---|
| `rcjserver` (i7-6700K) | 0.92 | calibrated on 23 December 2026 |
| `nightly` (GitHub runner) | 1.0 | **not calibrated**: the CPU is not known yet |

The `rcjserver` factor is the reference time of both suites over its time for both:
(123 + 119) / (146 + 117). Its pytest run took 146 s at 8 workers and its browser tests 117 s at
4 workers, each suite running alone. A full `ci-local` run runs both side by side, so its times
read higher.

To set the nightly factor, open the `tests` job of the first nightly run after this reaches
`main`. The "CPU model" step names the CPU, and the pytest and browser summary lines give the
times. Divide the sum of the two reference times below by the sum of the two nightly times. Do
this while the suites are still the ones that were calibrated.

## How to measure

The calibration of 23 December 2026 measured on an AMD Ryzen 9 7900X with a Docker Desktop VM
limited to 12 threads and 16 GB, all inside Linux containers:
`mcr.microsoft.com/playwright/python:v1.64.1-noble` and `postgres:16` with its data on tmpfs and
`fsync` off. The code was `b1766bbfe` (#799) merged with `15af13c71` (#807). The browser tests' 4
workers and `--no-migrations` come with #807.

1. Run `uv run pytest -n auto --dist loadgroup` (12 workers) once and discard it: it creates and
   migrates the worker databases, which the timings leave out.
2. Time two more runs: 78 s and 81 s.
3. Time the browser tests twice, on 4 workers, with `--create-db --no-migrations` as
   `scripts/browser-tests.sh` runs them with #807: 76 s and 78 s.

Take the time from pytest's summary line, on an otherwise idle machine.

The 7900X is faster than the reference, so the times are scaled by PassMark CPU Mark
(cpubenchmark.net, 23 December 2026). The reference CPU is the Ryzen 7 5700X (8 cores, 16
threads): 26,535. The 7900X scores 51,204 on 12 cores with SMT (24 threads). On an idle host the
VM's 12 vCPUs each get a physical core of their own, so they score the whole chip minus SMT's gain
(about 25 %): 51,204 / 1.25 ≈ 40,963. Reference time = measured time × 40,963 / 26,535 (1.54):
**pytest about 123 s, browser tests about 119 s**. The SMT share is an estimate; a run on a real
8-core PC replaces it.

A factor belongs to the machine, not to the suite. Calibrate again only when a shared machine
changes.

## Accepted trade-offs

By decision, these guard tests run nightly in the `sweep` tier, not in the default run: login
bypass, unlogged writes, unaudited models, route classification and audit migrations. A change
that breaks one can merge before a test sees it.

The audit guard (`tests/audit_guard.py`) also does not see bulk writes made while a module world
is built.

## The rule for a reduction

A reduction loses **at most 1 point** of default-run line coverage (`core soccer rescue
documents inspection interviews`). It moves tests to the nightly `sweep` tier instead of
deleting them: mark them `@pytest.mark.sweep` and they still run every night.

## How to cut a suite

`scripts/test_cost.py` does the measuring, picking and marking:

```sh
uv run python scripts/test_cost.py measure          # per-test time and coverage
uv run python scripts/test_cost.py rank > test-results/cost/picks.tsv
# read picks.tsv and delete the lines whose test should stay
uv run python scripts/test_cost.py mark test-results/cost/picks.tsv
uv run python scripts/test_cost.py merge FILE       # one shared world for a file's plain tests
```

`rank` covers the pytest suite only and stops at the 1-point limit. It also lists tests that save
almost no time: `--seconds N` stops once N test seconds are saved. It sees lines, not rules:
keep a test that alone checks a rule, and keep the view tests that browser tests rely on
(`--keep`). The browser tests have no sweep tier.

### pytest: what #799 did, in order

It took the default run from about 28 minutes to under 3 on `rcjserver`.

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

### Browser tests: what #807 does, in order

None of this is in the code until #807 merges. There it takes them from about 12 minutes to about 2
on `rcjserver`.

1. Lower the fixed cost of each test: build the database from the models (`--no-migrations`),
   delete the written rows instead of flushing, wait for the page's own requests instead of
   `networkidle`.
2. Run on 4 xdist workers.
3. Record a trace only when asked (`BROWSER_TRACE=1`).
4. Merge tests that open the same page into one test per flow, replace fixed sleeps with waits
   on the condition, and delete what a view test or a kept widget test covers.
5. Keep the managed Python in the uv cache volume.
6. Cut a second round of small features and restated rules.
7. Have a reviewer read the covering test named for every deleted check, and restore the checks
   nothing else covers.

A browser test stays only for what a view test cannot see: JavaScript, focus and layout.
