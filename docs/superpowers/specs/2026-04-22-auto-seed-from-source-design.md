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
   in §9.
2. **Auto-seed is populate-only.** The service writes `StageEntry` rows
   (seed 1..N) from source standings; it does **not** call
   `generate_single_elim` itself. Fixture generation remains a
   separate action. This is a deliberate amendment to the parent
   spec's §7.4 prose — see §10 below.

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
  concurrency table (§18) aligned. See §10 below for the precise
  replacement text.

### 1.3 Package rationale

`soccer/services/` is a new package. `soccer/fixtures/` is Match-
writing; `core/` is model- and view-layer. Auto-seed is cross-table
orchestration (source standings → target entries) that belongs in
neither. A new package provides a clean home and a precedent for
future cross-table services (for example, a later "reset stage"
operation that clears matches + entries together).

## 2. Service API

```python
# soccer/services/auto_seed.py

@dataclass(frozen=True)
class AutoSeedResult:
    entries: list[StageEntry]   # newly-written rows, seed-ordered
    tied_at_cut: list[Team]     # teams whose qualification was
                                # fallback-decided; empty on clean
                                # seed; non-empty iff confirm_tied
                                # was passed through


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


def auto_seed_from_source(
    target_stage: Stage,
    *,
    confirm_tied: bool = False,
    actor: User | None = None,
) -> AutoSeedResult: ...
```

### 2.1 Inputs

- `target_stage`: a `core.Stage` with `stage_type='single_elim'` whose
  `soccer_config.seed_source_stage` is set.
- `confirm_tied`: when `True`, the service proceeds past the tie-at-
  cut gate. The view sets this on the confirmed-POST path.
- `actor`: for auditlog attribution via `actor_context(actor)`
  (existing pattern from `soccer/fixtures/common.py`).

### 2.2 Transaction protocol

All steps run inside a single `transaction.atomic()` block wrapped in
`actor_context(actor)`:

1. Lock both stages with `select_for_update`, ordered by `stage.pk ASC`
   to keep the lock-order graph acyclic against any reverse flow.
2. Preflight — each raises `AutoSeedError` with a host-facing message:
   - target has `soccer_config` with `seed_source_stage` non-null;
   - target `stage_type == 'single_elim'` and `se_bracket_size` set;
   - target has zero `Match` rows at all (if any `status='completed'`,
     the message is the AC-specified "blocked when completed" wording;
     for scheduled-but-uncompleted matches the message is "reset
     fixtures before re-seeding");
   - target has zero `StageEntry` with `status IN ('advanced',
     'eliminated')` (those are downstream pipeline outputs; their
     presence signals corruption);
   - `target.league.tournament_id == seed_source_stage.league.tournament_id`
     (also enforced by `SoccerStageConfig.clean()`; re-checked here
     because admin `.update()` can bypass `clean()`).
3. `select_for_update` source `StageEntry` rows where
   `status IN ('active', 'withdrawn')` — these are exactly the rows
   `standings.compute()` reads, so locking them makes the
   computation serialisable against source roster edits.
4. Compute source standings via `soccer.standings.compute(
   seed_source_stage)`.
5. Let `N = target.soccer_config.se_bracket_size`. Let `A = number of
   rows returned by compute()` (compute returns exactly the
   active-plus-withdrawn set).
6. If `A < N`: raise `AutoSeedError(
   f"Target stage needs N={N} teams but source stage has A={A} "
   f"available.")` (AC: supply short).
7. Take `top_N = rows[:N]`. Detect cut-line tie: scan rows at zero-
   indexed positions `N-2`, `N-1`, and `N` (i.e., last two qualifiers
   + first non-qualifier); if **any** of those rows has
   `resolved_by_fallback=True`, treat the cut as fallback-decided.
   Collect the affected teams (every row in a tied run that touches
   the `N-1`/`N` boundary) into `tied_teams`. If non-empty and
   `confirm_tied is False`: raise `AutoSeedTieAtCut(
   tied_teams, cut_position=N, source_rows=rows)`.
8. `select_for_update` target `StageEntry` and `Match` rows.
9. Replace target entries: delete all existing target `StageEntry`
   rows (we know no matches reference them — step 2 guaranteed no
   matches exist). Then `bulk_create` new rows with `team=row.team`,
   `seed=rank`, `status='active'`, for each row in `top_N`.
10. Stamp `target.soccer_config.auto_seeded_at = timezone.now()`;
    save with `update_fields`.
11. Log at INFO with the fields described in §4.3.
12. Commit. Return `AutoSeedResult(entries, tied_at_cut)`.

### 2.3 Tie-at-cut detection

A row carries `resolved_by_fallback=True` when its
`(points, goal_diff, h2h_points, h2h_goal_diff)` equals the row above
it in the ranked output (see `standings._apply_fallback` and §8 of
the parent spec). The AC requires the modal only when qualification
was decided by the fallback — not when the fallback merely affected
within-qualifier seeding.

Concretely: the cut sits between zero-indexed rank `N-1`
(last qualifier) and rank `N` (first non-qualifier). The cut is
fallback-decided iff at least one row at rank `N-1`, `N`, **or** the
row at `N-2` that shares `(points, GD, h2h_points, h2h_GD)` with rank
`N-1` was the fallback branch. In practice the simple rule is:
scan ranks in `{N-2, N-1, N}` and flag when any is
`resolved_by_fallback=True` AND is in a tied run that straddles the
`N-1`/`N` boundary.

Tied runs entirely above the cut (e.g., rank 2 vs 3 when `N=8`) do
**not** trigger the modal — they affect bracket seeding inside the
qualifying set but not qualification itself. The spec is explicit:
*"if any team's qualification was decided ONLY by the fallback."*

Boundary note: when `A == N` exactly (supply meets demand on the
nose), there is no row at index `N`; the "straddles the boundary"
predicate is trivially false (no one is on the "out" side), so the
modal does not fire. Any fallback-decided ranks are entirely within
the qualifying set and fall under the "does not trigger" rule above.
When `A > N`, both sides exist and the boundary check runs normally.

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
  carries `confirmed=1` and commits).
- `post(request, ...)`:
  - reads `confirmed = request.POST.get("confirmed") == "1"`;
  - calls `auto_seed_from_source(stage, confirm_tied=confirmed,
    actor=request.user)`;
  - on `AutoSeedTieAtCut` → render the confirm template with
    the exception's data (200);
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
  points, GD, H2H points, H2H GD, rank, qualifies (✓/✗). This lets
  the host eyeball the fallback's ordering before committing.
- **Confirm and populate** button — a form POSTing to the same URL
  with a hidden `confirmed=1`.
- **Cancel** link back to the entries list.

If source results change between the first POST and the confirm
POST, the service re-runs against the current state: a different
tie re-raises `AutoSeedTieAtCut` (and the template re-renders with
the new pair), while a tie that resolved itself silently commits.
This is the primary reason we chose "confirm re-runs the service"
instead of token-based state: the transaction is already the
source of truth.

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
  the target is a fail-closed error (signals that the pipeline has
  already moved on; re-seeding here would corrupt downstream state).
- Presence of any `Match` row on the target is a fail-closed error
  (see §2.2 step 2 for the two messages).

### 4.2 Source-side edges

- **Source `status='withdrawn'` entries** appear in
  `standings.compute()` output and count toward `A`. A withdrawn
  team that finished in a qualifying rank still gets a seed; the
  host can manually withdraw the target-stage entry afterwards if
  needed. Matches parent spec §7.4 step 4.
- **Source incomplete** (some matches still SCHEDULED) — auto-seed
  runs against the current partial standings. Host is expected to
  wait until the source is complete; if they don't, the re-run
  semantics let them fix it as long as no target match has landed.
- **Source tied-at-cut with withdrawn team above the line** — the
  withdrawn team still qualifies by rank. The modal shows them in
  the tied table with their status (UI affordance: consider
  indicating `(withdrawn)` next to the team name so the host sees
  the full picture before confirming). Treated as UI polish;
  implementation detail lives in the template.

### 4.3 Logging

Single INFO line per invocation, matching the fixture generators'
format:

```
Auto-seed: target=<pk> source=<pk> N=<bracket_size> A=<available>
tied_at_cut=<count> confirmed=<bool> actor=<username>
```

A defensive WARNING is emitted if `A < N` is reached via a direct
POST (should be unreachable past the button gate).

## 5. Permissions

- Host-only (matches every other mutating view in this app).
- `_StageScopedMixin` rejects cross-tournament / cross-league URL
  tampering with 404.
- Editors are scorekeepers and explicitly do not see or touch this
  button; all stage-config CRUD is Host-only. Enforced by
  `HostRequiredMixin` and covered by `test_editor_gets_403` in §6.2.

## 6. Tests

### 6.1 Service tests — `soccer/tests/test_auto_seed.py`

All run under `@pytest.mark.django_db(transaction=True)`.

Happy path:
- `test_seeds_top_n_from_source_standings`.
- `test_idempotent_re_run_picks_up_updated_standings`.
- `test_ignores_source_ranks_beyond_n`.
- `test_withdrawn_source_entries_count_in_supply`.

Supply short:
- `test_aborts_when_supply_insufficient` — error message contains
  `N=<X>` and `A=<Y>` literally.

Tie-at-cut:
- `test_tie_at_cut_raises_without_confirmation`.
- `test_tie_at_cut_inside_qualifiers_does_not_trigger` — validates
  the cut-line-only rule in §2.3.
- `test_tie_at_cut_proceeds_with_confirm_tied_true`.
- `test_confirm_tied_ignored_when_no_tie` — `tied_at_cut == []`.

Blocked states:
- `test_blocked_when_target_has_completed_match`.
- `test_blocked_when_target_has_scheduled_match`.
- `test_blocked_when_target_has_advanced_entries`.

Config / type guards:
- `test_aborts_when_target_stage_not_single_elim`.
- `test_aborts_when_seed_source_stage_missing`.
- `test_aborts_when_source_and_target_cross_tournaments`.

Concurrency (PostgreSQL-only; skip on SQLite with the established
marker pattern from `test_swiss_fixtures.py`):
- `test_concurrent_auto_seed_serialises_on_target_lock`.

Audit attribution:
- `test_actor_context_attaches_auditlog_user`.

### 6.2 View tests — `core/tests/test_auto_seed_views.py`

Auth/scope:
- `test_anonymous_redirected_to_login`.
- `test_non_host_gets_403`.
- `test_editor_gets_403`.
- `test_wrong_tournament_in_url_404s`.
- `test_wrong_league_in_url_404s`.

UX flow:
- `test_get_not_allowed` (405).
- `test_post_happy_path_renders_success_message_and_redirects_to_list`.
- `test_post_tie_at_cut_renders_confirm_template`.
- `test_confirm_post_writes_entries`.
- `test_confirm_post_re_raises_on_new_tie`.
- `test_confirm_post_succeeds_silently_when_tie_resolved_meanwhile`.
- `test_supply_short_error_as_flash_message`.
- `test_blocked_completed_match_error_as_flash`.

URL reverse:
- `test_url_reverse_produces_expected_path`.

### 6.3 Button-gate tests (extend `core/tests/test_stage_entry_views.py`)

- `test_populate_button_hidden_when_seed_source_stage_none`.
- `test_populate_button_hidden_when_target_is_rr`.
- `test_populate_button_hidden_when_target_has_matches`.
- `test_populate_button_visible_for_host_on_se_target_with_source`.
- `test_populate_button_hidden_for_non_host`.

## 7. Non-goals

- RR / Swiss target stages (v1 deferred — see §0, §9).
- Auto-generating fixtures as part of the same operation (see §0,
  §10 — fixture generation is a separate call).
- "Reset & re-seed" once target matches exist (out of scope; host
  uses the existing unfreeze + manual-delete paths in v1).
- Token-based confirm-page state. The transaction's re-compute on
  confirm is the correctness primitive; a hash-of-state token would
  be redundant machinery.
- Preserving manually-added target entries across a re-run. Support
  burden ≫ value at this stage.

## 8. Open questions

None blocking. Two minor UX polish items deferred to template
implementation:

- Should the confirm table include a `(withdrawn)` tag when a
  tied-at-cut team is a withdrawn source entry? (Recommended: yes,
  small text after the team name.)
- Flash message wording for supply-short — aim for action-oriented
  ("shrink the bracket to A=Y, unwithdraw teams, or manually
  populate") per parent spec §7.4 step 4's host options.

## 9. Extension points

RR / Swiss target support would add:

- `SoccerStageConfig.teams_per_group` (PositiveInt, null) and a
  seed-distribution policy enum (snake draft, round-robin across
  groups, etc.).
- A per-target-type dispatch inside `auto_seed_from_source` that
  computes `N` and assigns `(group, seed)` per policy.
- Additional service tests for each distribution policy.

The current public API (`auto_seed_from_source(target_stage, ...)`)
does not need to change. The dispatch is an internal detail.

## 10. Parent spec amendment (§7.4)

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
