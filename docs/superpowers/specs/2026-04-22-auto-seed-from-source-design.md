# Auto-seed from previous stage — Design Spec

**Issue:** [#25 — Auto-seed from previous stage](https://github.com/robocup-junior/rcj-scoreboard/issues/25)
**Parent spec:** [`2026-04-15-rcj-scoreboard-design.md`](2026-04-15-rcj-scoreboard-design.md) §7.4, §8
**Handoff inputs:** [`2026-04-19-stageentry-management-design.md`](2026-04-19-stageentry-management-design.md) §1 + §12 (deferred "Populate from source stage standings" button)
**Depends on:** #14 (StageEntry CRUD), #20 (RR fixtures), #21 (standings), #22 (Swiss), #23 (SE)
**Status:** design

---

## 0. Scope decisions

Two scope choices taken before design (see brainstorming transcript):

1. **v1 supports Single-Elim (SE) target stages only.** Round-robin and
   Swiss targets need group-layout + seed-distribution decisions with
   no existing fields on `SoccerStageConfig`. Deferred until someone
   requests them with a concrete use case; extension point documented
   in §7 (non-goals).
2. **Auto-seed is populate-only.** The service writes `StageEntry` rows
   (seed 1..N) from source standings; it does **not** call
   `generate_single_elim` itself. Fixture generation remains a
   separate action. This is a deliberate amendment to the parent
   spec's §7.4 prose — see §9 below.

This separation is driven by blast radius (auto-seed corrupts cheap
entries, not expensive matches), test surface (two small services
tested independently), and consistency with the handoff from #14 (the
button lives on the entries list, next to "Copy all teams from
league" — also a populate-only action).

## 1. Architecture

### 1.1 New files

- `soccer/services/__init__.py` — new package for cross-table
  orchestration that isn't pure table-shape code (`core/`) or
  pairing algorithms (`soccer/fixtures/`).
- `soccer/services/auto_seed.py` — the `auto_seed_from_source`
  service plus the `AutoSeedError` / `AutoSeedTieAtCut` exception
  classes and the `AutoSeedResult` dataclass.
- `core/auto_seed_views.py` — `StageEntryPopulateFromSourceView`
  (single POST-only CBV; first POST may render a confirm template
  instead of committing).
- `templates/stage_entry/populate_from_source_confirm.html` — the
  tie-at-cut confirmation page.
- `soccer/tests/test_auto_seed.py` — service-layer tests.
- `core/tests/test_auto_seed_views.py` — view-layer tests.

### 1.2 Modified files

- `templates/stage_entry/list.html` — add "Populate from
  {{ source_stage }} standings" button, gated on
  `can_populate_from_source` (see §3.2 for the full gate).
- `core/tournament_urls.py` — one new route,
  `entry_populate_from_source`.
- `core/stage_entry_views.py` — `StageEntryListView.get_context_data`
  computes `can_populate_from_source` and exposes the source stage
  for the button label.
- `docs/superpowers/specs/2026-04-15-rcj-scoreboard-design.md` — §7.4
  rewritten to describe auto-seed as populate-only, and the
  concurrency table (§18) aligned. See §9 below for the precise
  replacement text.

### 1.3 Package rationale

`soccer/services/` is a new package. `soccer/fixtures/` is Match-
writing; `core/` is model- and view-layer. Auto-seed is cross-table
orchestration (source standings → target entries) that belongs in
neither.

## 2. Service API

```python
# soccer/services/auto_seed.py

@dataclass(frozen=True)
class AutoSeedResult:
    entries: list[StageEntry]   # newly-written rows, seed-ordered
    tied_at_cut: list[Team]     # teams whose qualification was
                                # fallback-decided; empty on clean
                                # seed; non-empty iff a matching
                                # confirm_cut was passed through


class AutoSeedError(Exception):
    """Host-facing auto-seed failure. Message is shown verbatim."""


class AutoSeedTieAtCut(AutoSeedError):
    """Fallback decided qualification at the cut line; host must confirm."""
    def __init__(
        self,
        tied_teams: list[Team],
        cut_position: int,
        source_rows: list[Row],
    ): ...


class ConfirmedCutSnapshot(NamedTuple):
    cut_position: int
    tied_ids: frozenset[int]
    qualifying_ids: frozenset[int]


def auto_seed_from_source(
    target_stage: Stage,
    *,
    confirm_cut: ConfirmedCutSnapshot | None = None,
    actor: User | None = None,
) -> AutoSeedResult: ...
```

### 2.1 Inputs

- `target_stage`: a `core.Stage` with `stage_type='single_elim'` whose
  `soccer_config.seed_source_stage` is set.
- `confirm_cut`: the `(cut_position, tied_ids, qualifying_ids)`
  snapshot the host agreed to when they clicked Confirm on the
  tie-at-cut modal. The service proceeds past the gate only when
  every field matches the currently-computed values; any mismatch
  — new team entered, result flipped, cut drifted — re-raises
  `AutoSeedTieAtCut`. `None` means "no confirmation" → raise on
  any tie. The view transport is a `django.core.signing`-signed
  token (salt `soccer.auto_seed.cut_snapshot`, 1-hour max age)
  round-tripped through a hidden form field; no server-stored
  state.
- `actor`: for auditlog attribution via `actor_context(actor)`
  (existing pattern from `soccer/fixtures/common.py`).

### 2.2 Transaction protocol

All steps run inside a single `transaction.atomic()` block wrapped in
`actor_context(actor)`:

1. Take the target stage write lock via `_lock_stage_for_write(
   target_stage)` (the existing StageEntry-CRUD convention from
   `core/stage_entry_views.py`). This serialises auto-seed against
   every other `StageEntry` writer on the target. Then `select_for_
   update` the source stage row (strictly by `stage.pk ASC` to keep
   the lock-order graph acyclic with any future cross-stage flow).
2. Preflight — each raises `AutoSeedError` with a host-facing message:
   - target has `soccer_config` with `seed_source_stage` non-null;
   - target `stage_type == 'single_elim'` and `se_bracket_size` set;
   - target has zero `Match` rows (unified message: *"reset
     fixtures before re-seeding"* — the completed vs scheduled
     split was removed post-review since both states block with
     identical remediation);
   - target has zero `StageEntry` with `status IN ('advanced',
     'eliminated')`;
   - target has zero `StageEntry` with `frozen_at IS NOT NULL` —
     frozen entries must be released through the explicit
     unfreeze audit path, not deleted silently by auto-seed;
   - `seed_source_stage.league_id == target_stage.league_id` AND
     `seed_source_stage.order < target_stage.order` AND
     `seed_source_stage.pk != target_stage.pk` — matches
     `SoccerStageConfig.clean()`'s existing invariants. Re-checked
     here because admin `.update()` can bypass `clean()`;
   - source stage has zero `Match.status='scheduled'` rows. A
     populate action that implies "final standings" must refuse to
     seed from a still-in-play source (see §4.2).
3. `select_for_update` source `StageEntry` rows where
   `status IN ('active', 'withdrawn')`.
4. `select_for_update` every source `Match` row. `standings.
   compute()` reads match rows to derive the sporting ranking;
   without this lock a concurrent result submission could alter
   the computed standings between preflight and the target write.
   Source stages must be finished (no scheduled matches, per
   preflight), so the row count is bounded.
5. `select_for_update` every `Team` referenced by an active or
   withdrawn source `StageEntry`, ordered by `team_id ASC`. Team
   rows carry `start_number` and `seed`, which feed the
   deterministic fallback in `standings._fallback_key`; without
   this lock a concurrent admin edit of `start_number` could
   shift the fallback ranking between compute and bulk_create.
   pk-ascending order keeps concurrent auto-seeds from
   deadlocking on overlapping team sets.
6. Compute source standings via `soccer.standings.compute(
   seed_source_stage)` — every read it performs is now under
   Team + Match + StageEntry locks acquired above.
7. Let `N = target.soccer_config.se_bracket_size`. Let `A =
   len(rows)` (compute returns exactly the active-plus-withdrawn
   set). If `A < N`: raise `AutoSeedError` with the supply-short
   wording in §4.3.
8. Assert `rows` is in rank-ascending order (a defensive guard
   against a future `standings.compute()` refactor changing the
   contract — raises `AutoSeedError`, not `AssertionError`, so
   Python `-O` cannot strip the check in production).
9. Detect cut-line tie per §2.3. If triggered, build the current
   `ConfirmedCutSnapshot` and compare to the caller's
   `confirm_cut`. Mismatch (including `confirm_cut=None`) raises
   `AutoSeedTieAtCut(tied_teams, cut_position=N, source_rows=rows)`.
10. Delete all existing target `StageEntry` rows (step 2 guaranteed
    no matches reference them). Validate `team.league_id ==
    target.league_id` for each top-N team against the
    already-locked Team rows (fail-closed cross-league guard).
    Insert fresh rows via `bulk_create`: `team=row.team`,
    `seed=rank`, `status='active'`, for rank 1..N.
11. Stamp `target.soccer_config.auto_seeded_at = timezone.now()`;
    save with `update_fields`.
12. Log at INFO with the fields described in §4.3.
13. Commit. Return `AutoSeedResult(entries, tied_at_cut)`.

### 2.3 Tie-at-cut detection

The AC requires the modal only when qualification (not internal
seeding) was decided by the deterministic fallback. The rule:

1. Build the *sporting key* `(points, goal_diff, h2h_points,
   h2h_goal_diff)` for each row.
2. Find the maximal run of adjacent rows — in ranked order — that
   share the sporting key and that include both rank `N-1` (the
   last qualifier) and rank `N` (the first non-qualifier).
3. If such a run exists AND at least one row in the run has
   `resolved_by_fallback=True`, the cut was fallback-decided. The
   affected `tied_teams` are every row in that run.
4. Otherwise the cut is clean: runs strictly above rank `N-1` or
   strictly below rank `N` are within-qualifier or within-
   eliminated ties and do not trigger the modal.

Boundary cases:
- When `A == N`, rank `N` does not exist; the straddling predicate
  is false and the modal never fires.
- When multiple rows share the sporting key but only the fallback
  distinguishes them, every row past the first carries
  `resolved_by_fallback=True` per `standings._apply_fallback` —
  step 3's "at least one" check catches it.

No new tie-group identifier on `Row` is needed; the run is derived
by scanning adjacent rows in the ranked output.

### 2.4 Bulk-create vs per-row save

Target entries are written via `bulk_create`. Like
`StageEntryBulkCopyView` (§6.6 of the #14 spec), this trades
auditlog granularity for speed. The trade-off is the same: the stage
is empty-or-being-reset at this moment, and a per-row audit trail
would be noise. Re-evaluate if #38 (audit UI) later wants per-seed
attribution.

## 3. View and template

### 3.1 `StageEntryPopulateFromSourceView`

- Composes `HostRequiredMixin + _StageScopedMixin` (same as
  `StageEntryBulkCopyView`). Editor role is scorekeeper-only and does
  not touch config CRUD.
- `http_method_names = ["post", "options"]` — GET is method-not-
  allowed. The confirm flow is POST-only end to end (first POST
  returns the confirm template as a 200 response; second POST
  carries a signed `confirmed_cut_token` and commits only if
  the decoded snapshot matches the current state).
- `post(request, ...)`:
  - reads `confirmed_cut_token` from `request.POST`, deserialises
    it with `django.core.signing` into a `ConfirmedCutSnapshot`
    (or `None` on bad/missing/expired/forged token);
  - calls `auto_seed_from_source(stage, confirm_cut=...,
    actor=request.user)`;
  - on `AutoSeedTieAtCut` → render the confirm template with
    a freshly-computed snapshot (rendered as a signed token in
    the hidden input) alongside the tied rows;
  - on other `AutoSeedError` → `messages.error(str(exc))` and
    redirect to the entries list;
  - on success → `messages.success` with the count and redirect.

### 3.2 Button placement + gate

Button is added to `templates/stage_entry/list.html` next to the
existing "Copy all teams from {league}" form.

`can_populate_from_source` is True iff **all** of:

- `can_edit` (host);
- `not is_frozen`;
- `stage.soccer_config` exists;
- `stage.soccer_config.seed_source_stage_id is not None`;
- `stage.stage_type == 'single_elim'` (v1 scope gate);
- target has no `Match` rows (either completed or scheduled).

The gate is computed in `StageEntryListView.get_context_data` and
exposed to the template alongside the source stage (for the button
label: *"Populate from {source.name} standings"*).

Clarification on the "no matches" clause: once fixture generation
has run, re-seeding requires resetting fixtures first, which is out
of scope for #25. The button hides rather than showing a disabled
state. A host who POSTs directly to the URL still gets a clean
`AutoSeedError` from the service (§2.2 step 2).

### 3.3 Confirm template

`templates/stage_entry/populate_from_source_confirm.html` renders:

- Breadcrumb matching the rest of the stage_entry templates.
- Banner: *"Qualification at the cut line was decided by start
  number — all sporting tiebreakers were equal. Review and confirm,
  or cancel and adjust start numbers / seeds manually."*
- A table of the tied teams with columns: start number, team name,
  points, GD, H2H points, H2H GD, rank, and a locally-computed
  "qualifies for target" column — `True` iff `rank <= N` (the
  target's `se_bracket_size`). **Do not** use `Row.qualifies`: that
  field is computed against the source stage's `num_qualifiers`,
  which can differ from `N` or be null. If a tied-at-cut team is a
  withdrawn source entry, show *(withdrawn)* after the team name.
- **Confirm and populate** button — a form POSTing to the same URL
  with a hidden `confirmed=1`.
- **Cancel** link back to the entries list.

If source state changes between the first POST and the confirm
POST, the service re-runs against the new state: a different tie
re-raises `AutoSeedTieAtCut` and the template re-renders with the
new pair; a resolved tie commits silently. The transaction is the
source of truth — no confirm-page token is needed.

### 3.4 URL

```python
path(
    "leagues/<str:abbrev>/stages/<int:pk>/entries/populate-from-source/",
    auto_seed_views.StageEntryPopulateFromSourceView.as_view(),
    name="entry_populate_from_source",
),
```

Placed in `core/tournament_urls.py` next to the other StageEntry
routes.

## 4. Edge cases and behaviour

### 4.1 Re-run semantics

Auto-seed is idempotent but destructive of prior target entries:

- Existing target `StageEntry` rows are **deleted** before the fresh
  set is written. Manual and auto-seeded rows are treated the same;
  mixing them is unsupported in v1.
- Presence of any `status IN ('advanced', 'eliminated')` entry on
  the target is a fail-closed error.
- Presence of any `Match` row on the target is a fail-closed error
  (see §2.2 step 2).

### 4.2 Source-side edges

- **Source `status='withdrawn'` entries** appear in
  `standings.compute()` output and count toward `A`. A withdrawn
  team that finished in a qualifying rank still gets a seed; the
  host can manually withdraw the target-stage entry afterwards if
  needed. Matches parent spec §7.4 step 4.
- **Source incomplete** (any `Match.status='scheduled'` on the
  source) → preflight refuses (§2.2 step 2, last bullet). The
  populate action advertises "final standings"; partial standings
  are not final. Rejection message: *"Source stage has N=X
  scheduled match(es); finish or cancel them before seeding."*
  Completed / forfeited / withdrawn-forfeit / cancelled are all
  acceptable terminal states.
- **Source tied-at-cut with withdrawn team above the line** — the
  withdrawn team still qualifies by rank. The confirm template
  displays *(withdrawn)* after the team name (§3.3).

### 4.3 Logging and error messages

Single INFO line per invocation, matching the fixture generators'
format:

```
Auto-seed: target=<pk> source=<pk> N=<bracket_size> A=<available>
tied_at_cut=<count> confirmed=<bool> actor=<username>
```

`A < N` is a real error path (not a defensive-unreachable
condition) — the button gate does not check supply. Log at ERROR
and surface the `AutoSeedError` with this message, action-oriented
per parent §7.4 step 4:

> *"Target stage needs N=X teams but source stage has A=Y
> available. Options: shrink the target bracket, reactivate a
> withdrawn source entry, or populate the remaining slots
> manually."*

## 5. Permissions

- Host-only (matches every other mutating view in this app).
- `_StageScopedMixin` rejects cross-tournament / cross-league URL
  tampering with 404.
- Editors are scorekeepers and explicitly do not see or touch this
  button; all stage-config CRUD is Host-only. Enforced by
  `HostRequiredMixin` and covered by `test_editor_gets_403` in §6.2.

## 6. Tests

Behavioral coverage the implementation must hit. Exact test names
are the implementer's call; the bullets enumerate *cases*, not
method signatures.

### 6.1 Service (`soccer/tests/test_auto_seed.py`)

All under `@pytest.mark.django_db(transaction=True)`.

- **Happy path.** Seeds top-N from source standings; `seed=1..N`
  matches rank order; `auto_seeded_at` stamped.
- **Idempotent re-run.** After a first seed, flipping a source
  result and re-running picks up updated standings (old target
  entries replaced wholesale).
- **Ignores ranks beyond N.** 10-team source, `N=4` → 4 entries
  written, not 10.
- **Withdrawn source entries count toward supply.** Mixed active +
  withdrawn source set; withdrawn finishers seeded by rank.
- **Supply short.** `A < N` → `AutoSeedError`; message contains
  literal `N=<X>` and `A=<Y>` and the action-oriented wording in
  §4.3; no writes.
- **Tie-at-cut without confirmation.** Cut run straddles `N-1`/`N`
  with at least one fallback-resolved row → `AutoSeedTieAtCut`; no
  writes.
- **Tie inside qualifying set does not trigger.** Fallback tie at
  rank 2 vs 3 with `N=8` → commits silently.
- **`confirm_tied=True` proceeds on a real tie.** Commits; return
  `tied_at_cut` non-empty.
- **`confirm_tied=True` is a no-op when no tie.** `tied_at_cut=[]`.
- **Blocked: completed target match.**
- **Blocked: scheduled-only target match.**
- **Blocked: target has advanced/eliminated entries.**
- **Blocked: source has scheduled matches** (new preflight, §4.2).
- **Config guards.** Target not SE; `seed_source_stage` null;
  cross-league source (mirrors `clean()`); source.order ≥
  target.order; source == target. Each raises with a distinct
  message.
- **Concurrency (PostgreSQL-only, SQLite-skip marker).** Two
  parallel `auto_seed_from_source` calls on the same target
  serialise on the stage-row lock; exactly `N` entries end state;
  no duplicates.
- **Audit attribution.** `actor=user` → auditlog entries on the
  new `StageEntry` rows carry that actor.

### 6.2 View (`core/tests/test_auto_seed_views.py`)

- **Auth/scope.** Anonymous → login redirect; non-host → 403;
  editor → 403; wrong league / wrong tournament in URL → 404.
- **Method gate.** GET → 405.
- **Happy-path POST** → entries written, success flash, redirect
  to list.
- **Tie-at-cut first POST** → 200 with confirm template, tied
  teams listed, no writes yet.
- **Confirm POST** with `confirmed=1` → commits, success flash.
- **Confirm POST after source shift** (different tie) → re-renders
  confirm template with the new pair, still no writes.
- **Confirm POST after source shift** (tie resolved) → commits
  silently.
- **Supply short** → error flash with `N=X, A=Y` wording; no
  writes.
- **Completed-target block** → error flash with AC wording.

### 6.3 Button-gate (extend `core/tests/test_stage_entry_views.py`)

Button hidden when: `seed_source_stage` is null; target is RR/Swiss
(v1 scope); target has any `Match` row; user is not host. Visible
when: host + SE target + source set + no matches.

## 7. Non-goals

- RR / Swiss target stages. v1 hard-fails non-SE targets; future
  support would dispatch inside `auto_seed_from_source` by target
  type without changing the public API.
- Auto-generating fixtures as part of the same operation. Fixture
  generation stays a separate service call (§0, §9).
- Re-seeding a target that already has matches. Out of scope for
  v1; no "reset fixtures" tooling exists yet that removes target
  `Match` rows. Once such tooling lands, auto-seed's target-match
  preflight will naturally compose with it.
- Server-stored confirm session state. The implementation landed
  on a `django.core.signing`-signed **stateless** token that
  round-trips through a hidden form field; the service's
  re-compute on confirm is still the correctness primitive (the
  token binds the snapshot, not the decision).
- Preserving manually-added target entries across a re-run.

## 8. Decisions (previously open)

- Confirm table shows *(withdrawn)* after tied-at-cut withdrawn
  source entries (§3.3).
- Supply-short error wording is the action-oriented string in §4.3.

## 9. Parent spec amendment (§7.4)

The parent spec's §7.4 describes auto-seed as a single atomic
operation that seeds *and* generates fixtures. This design splits
those into separate services. §7.4 should be rewritten to match.
Concretely:

- Replace step 8 (*"Proceeds with stage-type-specific generation"*)
  with a paragraph stating that auto-seed commits after writing
  `StageEntry` rows, and that fixture generation is a separate
  call (`generate_single_elim` etc.) that the host triggers
  independently.
- Replace the concurrency table row for "Auto-seeding a stage" (§18)
  with the narrower contract: locks are on source and target
  `StageEntry` + target `Match` rows only (the target `Match`
  lock is for the "no matches exist" check, not for writes).
- Add a note that v1 supports SE targets only; RR/Swiss target
  auto-seed is tracked for a future issue.

The AC list in §17 stays as-is — every item still holds under the
populate-only semantics.
