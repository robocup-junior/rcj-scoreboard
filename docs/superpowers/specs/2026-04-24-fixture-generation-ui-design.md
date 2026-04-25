# First-stage fixture generation UI — design

**Issue:** [#53](../../../issues/53) — First-stage fixture generation UI
(RR / Swiss round 1 / SE)

**Status:** approved; implementation plan pending.

## 1. Problem

The three soccer fixture generators (`generate_round_robin`,
`generate_swiss_round`, `generate_single_elim`) have no host-facing UI
trigger. Today the only caller outside tests is
`soccer/advance_views.py:313`, which invokes `generate_single_elim`
from inside the advance-stage pipeline — SE-only, and only when
advancing *into* an SE target from a prior stage.

For a freshly-created first stage (and for every first RR and first
Swiss round, regardless of whether they came from advance), a host
currently has to drop to the Django shell to get matches into the
system. This design adds a host-facing confirm-and-generate UI for
initial fixture generation across all three stage types.

## 2. Scope

### In scope

- A new confirm page at
  `/t/<slug>/leagues/<abbrev>/stages/<pk>/fixtures/new/` (GET) that
  shows the generator plan and preconditions.
- POST to the same URL that dispatches to the correct generator by
  `stage.stage_type`.
- A `generate_fixtures(stage, *, actor)` dispatcher in
  `soccer/fixtures/__init__.py`.
- "Generate fixtures" CTA on `templates/stage_entry/list.html`.
- Post-generation match + round counts on the stage row in
  `templates/league/detail.html`.
- Extending `StageUnfreezeView` to also delete `Match` + `StageRound`
  rows when unfreezing, so the regeneration flow works.

### Out of scope

- Swiss next-round (R2+) generation. Different operational mode —
  filed as a separate issue.
- Auto-place schedule UI. This design only links to it from the
  success flash.
- Any change to the three per-type generators themselves. They are
  shipped (#20, #22, #23); this design layers UI on top.

## 3. Architecture

### 3.1 Where things live

| Piece | Location | Precedent |
| --- | --- | --- |
| View (GET + POST) | `core/fixture_generation_views.py` | `core/auto_seed_views.py` |
| URL routes (`tournament:` namespace) | `core/tournament_urls.py` | entry management routes |
| Template | `templates/stage/generate_fixtures_confirm.html` | `templates/stage_entry/unfreeze_confirm.html` |
| Dispatcher | `soccer/fixtures/__init__.py` | — (new public fn) |
| Precondition logic | helpers beside the view in `core/fixture_generation_views.py` | — |
| Tests | `core/tests/test_fixture_generation_views.py` | `core/tests/test_stage_entry_views.py` |

**Rationale.** The view follows the `auto_seed_views.py` precedent:
host-facing chrome in the `tournament:` namespace, body calls a soccer
service. Keeping it out of `soccer/` avoids forcing either a
`soccer:`-namespace URL (AC forbids) or a cross-app import into
`core/tournament_urls.py` for one view.

The view is soccer-coupled today (it calls `soccer.fixtures`
directly). When a second discipline is actually added, the refactor —
either a discipline dispatch at the top of the view, or per-discipline
views — happens then, not speculatively.

### 3.2 Terminology

The codebase distinguishes two overlapping sports terms deliberately;
this design keeps the split:

- **"Fixtures"** = the generated schedule, used in action/verb form.
  Button label "Generate fixtures", URL `.../fixtures/new/`,
  `FixtureGenerationError`, spec §7 "Fixture generation".
- **"Matches"** = individual `Match` rows. Used in counts and
  references to specific games. "24 matches", "removed 24 matches",
  `_assert_no_existing_matches`.

## 4. URL + routing

Two `path(...)` entries in `core/tournament_urls.py` pointing at the
same view class — one named `stage_generate_fixtures_confirm` (used by
templates linking to the GET page) and one named
`stage_generate_fixtures` (used as the form `action`). Same shape as
the existing `entry_list` / `entry_create` split, where separate names
exist for separate link targets.

```python
path(
    "leagues/<str:abbrev>/stages/<int:pk>/fixtures/new/",
    fixture_generation_views.StageGenerateFixturesView.as_view(),
    name="stage_generate_fixtures_confirm",
),
path(
    "leagues/<str:abbrev>/stages/<int:pk>/fixtures/new/",
    fixture_generation_views.StageGenerateFixturesView.as_view(),
    name="stage_generate_fixtures",
),
```

Both names resolve to the identical URL; Django picks one on reverse
but either suffices for the form POST.

## 5. Dispatcher — `soccer.fixtures.generate_fixtures`

Added to `soccer/fixtures/__init__.py`:

```python
def generate_fixtures(stage, *, actor=None):
    """Dispatch to the correct per-type generator for ``stage``.

    Returns whatever the per-type generator returns
    (list[Match] for RR/SE, StageRound for Swiss). Raises
    FixtureGenerationError for unsupported stage_type values.
    """
    if stage.stage_type == STAGE_TYPE_ROUND_ROBIN:
        return generate_round_robin(stage, actor=actor)
    if stage.stage_type == STAGE_TYPE_SWISS:
        return generate_swiss_round(stage, actor=actor)
    if stage.stage_type == STAGE_TYPE_SINGLE_ELIM:
        return generate_single_elim(stage, actor=actor)
    raise FixtureGenerationError(
        f"Stage {stage.name!r} has unsupported stage_type={stage.stage_type!r}."
    )
```

Added to `__all__`. The three per-type generators stay public —
`advance_views.py:313` continues to call `generate_single_elim`
directly (the SE-only pipeline shouldn't route through a
type-dispatched indirection).

The return shape is intentionally heterogeneous. The view contains
one tiny `_summarise(result) -> int` helper that returns the
created-match count — `len(result)` when `result` is `list[Match]`,
and `result.matches.count()` (including the bye row, if any) when
`result` is a `StageRound`. No homogenising wrapper around the
generators themselves — that would require changing three public
signatures for one caller.

Only the match count is consumed (by the success flash). Round
count in the league-detail pill is derived separately from DB state
in §10 — it doesn't flow through `_summarise`.

## 6. View — `StageGenerateFixturesView`

```python
class StageGenerateFixturesView(HostRequiredMixin, _StageScopedMixin, View):
    template_name = "stage/generate_fixtures_confirm.html"
    http_method_names = ["get", "post", "head", "options"]

    def _context(self):
        stage = self.get_stage()
        return {
            "tournament": self.tournament,
            "league": self.get_league(),
            "stage": stage,
            "plan": _build_plan(stage),
        }

    def get(self, request, *args, **kwargs):
        return render(request, self.template_name, self._context())

    def post(self, request, *args, **kwargs):
        stage = self.get_stage()
        try:
            result = generate_fixtures(stage, actor=request.user)
        except FixtureGenerationError as exc:
            ctx = self._context()
            ctx["error_message"] = _first_message(exc)
            return render(request, self.template_name, ctx)
        match_count = _summarise(result)
        messages.success(
            request,
            f"Generated {match_count} match{pluralize(match_count, 'es')}. "
            f"Next: auto-place the schedule (coming soon).",
        )
        return redirect("tournament:entry_list",
            slug=self.tournament.slug,
            abbrev=self.get_league().abbrev,
            pk=stage.pk,
        )
```

Key points:

- `http_method_names` strips PUT/PATCH/DELETE/TRACE — mirrors
  `StageEntryCreateView` to close the "CSRF'd PUT bypasses freeze"
  hole.
- `HostRequiredMixin` → editors get 403, viewers/anon get 404
  (visibility-first) or login redirect.
- No `transaction.atomic()` in the view. Each per-type generator
  already wraps itself with `transaction.atomic()` +
  `SELECT FOR UPDATE` on the Stage row; a second transaction here
  would be redundant and would shift the lock boundary.
- On error, the GET-style context is recomputed so preconditions
  reflect the post-attempt state (a race may have changed them).

### 6.1 Preconditions re-evaluated on POST

The dispatcher re-acquires the stage lock and runs the per-type
generator's own guards inside the transaction. The view's
precondition computation on GET is *advisory UI* — the authoritative
check is inside the generator. If the UI says "ok" but a racing
entry-withdraw flips a group to `n==0` between GET and POST, the
generator raises `FixtureGenerationError` and the view re-renders
the confirm page with the message inline. This is exactly the model
`entry_create` uses against the freeze check.

## 7. View-model — `_FixtureGenPlan`

Pure read, built in `core/fixture_generation_views.py._build_plan(stage)`.
Fields on the dataclass:

- `stage_type_display: str` — e.g. `"Round robin"`,
  `"Swiss"`, `"Single elimination"`. From
  `stage.get_stage_type_display()`.
- `generator_name: str` — e.g. `"generate_round_robin"`. Shown in a
  muted-mono row for log-correlation.
- `active_entry_count: int` —
  `stage.entries.filter(status=ACTIVE).count()`.
- `predicted_match_count: int` — see §7.1.
- `predicted_round_count: int | None` — see §7.1.
- `preconditions: list[_Precondition]` — ordered check rows.
- `can_generate: bool` —
  `all(p.status != FAIL for p in preconditions)` AND
  `active_entry_count > 0` AND not already frozen.

`_Precondition` is a `NamedTuple`:

```python
class _Precondition(NamedTuple):
    label: str       # short row title
    status: str      # "ok" | "warn" | "fail"
    detail: str      # secondary line / help text
```

### 7.1 Per-stage-type preconditions + counts

**Round robin** (`STAGE_TYPE_ROUND_ROBIN`):

- Precondition rows:
  - `soccer_config.rr_legs IS NOT NULL` — fail if missing.
  - For each group key in `{None, 1, 2, …}`:
    - `n == 0` → fail ("Group {k} has no active entries.").
    - `n == 1` → warn ("Group {k} has 1 entry; 0 matches will be generated for this group.").
    - `n >= 2` → ok.
  - "No existing matches" (fail if any — the generator's
    `_assert_no_existing_matches` gate).
- `predicted_match_count = sum(rr_legs * n * (n-1) // 2 for each group with n >= 2)`.
- `predicted_round_count = rr_legs * (max_group_size - 1)` when every
  group has the same size; `None` otherwise (shown as `—`).

**Single elimination** (`STAGE_TYPE_SINGLE_ELIM`):

- Precondition rows:
  - `soccer_config.se_bracket_size IS NOT NULL` — fail if missing.
  - `2 <= active_entries <= bracket_size` — fail if `t==0` ("no
    participants"), `t==1` ("degenerate bracket"), or
    `t > bracket_size` ("widen bracket or withdraw teams").
  - "No existing matches" — fail if any.
- `predicted_match_count` — computed by calling `_bracket_plan(t,
  bracket_size, has_bronze=tournament.has_third_place_match,
  code_prefix="")` in dry-run mode (no DB writes, just the pure
  planner) and returning `len(specs)`. Using the same function the
  generator uses guarantees the prediction stays in sync without a
  parallel formula.
- `predicted_round_count = int(math.log2(bracket_size)) +
  (1 if bronze_will_emit else 0)`.

**Swiss round 1 only** (`STAGE_TYPE_SWISS`):

- Precondition rows:
  - `soccer_config.swiss_rounds IS NOT NULL` — fail if missing.
  - `active_entries >= 2` — fail otherwise.
  - Parity: warn when `active_entries` is odd ("One auto-bye
    will be created and auto-completed for this round.").
  - "No existing matches" — fail if any. This row is how we
    enforce "R1 only" at the UI layer. R2+ is out of scope and
    will have its own entry point.
- `predicted_match_count = (active_entries + 1) // 2` (counts the
  bye row).
- `predicted_round_count = 1` (this POST generates round 1 only;
  `swiss_rounds` is shown as context in the summary but not as the
  count this action produces).

## 8. Template — `stage/generate_fixtures_confirm.html`

Extends `tournament/_base_tournament.html`. Uses the breadcrumb
pattern from `unfreeze_confirm.html`.

Section order:

1. Breadcrumb: League → Stage → "Generate fixtures".
2. Heading: `Generate fixtures — {{ stage.name }}`.
3. Summary card (dl-style rows):
   - Stage type: `{{ plan.stage_type_display }}`
   - Generator: `{{ plan.generator_name }}` (mono, muted)
   - Active entries: `{{ plan.active_entry_count }}`
   - Predicted: `{{ plan.predicted_match_count }} match{pluralize}`
     {% if plan.predicted_round_count %} · `{{ plan.predicted_round_count }} round{pluralize}`{% endif %}.
4. Warning alert: *"Generating fixtures locks the participant list.
   To change teams or seeds afterwards you'll need to unfreeze, which
   also deletes the matches."*
5. Preconditions table: one row per check with a pass/warn/fail icon
   + label + detail.
6. Error banner (only rendered when `error_message` is in context —
   POST-error re-render path).
7. Form:
   ```html
   <form method="post" action="{% url 'tournament:stage_generate_fixtures' ... %}">
     {% csrf_token %}
     <button type="submit" class="btn btn-primary"
             {% if not plan.can_generate %}disabled{% endif %}>Generate</button>
     <a class="btn btn-outline-secondary" href="{% url 'tournament:entry_list' ... %}">Cancel</a>
   </form>
   ```

## 9. `stage_entry/list.html` — CTA placement

Add to the existing `{% block tournament_actions %}` block, alongside
"+ Add team":

```django
{% if can_edit and not is_frozen and entries %}
  <a class="btn btn-primary"
     href="{% url 'tournament:stage_generate_fixtures_confirm'
                  slug=tournament.slug abbrev=league.abbrev pk=stage.pk %}">
    Generate fixtures
  </a>
{% endif %}
```

Gating:

- `can_edit` — host-only chrome.
- `not is_frozen` — once generated, entries are frozen; the button
  reappears only after an unfreeze.
- `entries` — no button on an empty stage. `entries.exists()` in the
  view's context already; reuse.

Direct URL access by an editor or viewer still hits the view's
`HostRequiredMixin` (editor → 403, viewer → 404), so removing the
CTA from chrome isn't load-bearing for security — it's just avoiding
a "looks clickable, then denies you" UX.

## 10. `league/detail.html` — post-success counts

Add a `stage.fixture_summary` attribute computed in
`LeagueDetailView.get_context_data` (not a DB column). Shape:

```python
@dataclass
class _FixtureSummary:
    match_count: int
    round_count: int | None
```

Returns `None` when no matches exist. Rendered inline in the
existing "Frozen" cell, next to the ❄ pill:

```django
{% if stage.has_frozen_entries %}
  <span class="pill warn">❄ frozen</span>
  {% if stage.fixture_summary %}
    <span class="mono" style="color:var(--mute)">
      · {{ stage.fixture_summary.match_count }} match{{ stage.fixture_summary.match_count|pluralize }}
      {% if stage.fixture_summary.round_count %}
        · {{ stage.fixture_summary.round_count }} round{{ stage.fixture_summary.round_count|pluralize }}
      {% endif %}
    </span>
  {% endif %}
{% endif %}
```

Per-type round-count derivation:

- Swiss: `stage.stage_rounds.count()`.
- SE: derived from `match.label` distinct prefixes
  (`F`/`SF`/`QF`/`R{N}`/`3RD`); `len(distinct_round_labels)`.
- RR: `rr_legs * (max_group_size - 1)` if all groups equal-sized,
  else `None`.

Match count across all three is just `Match.objects.filter(stage=stage).count()`.

## 11. `StageUnfreezeView` extension

Issue AC: *"Unfreeze (existing) deletes matches, then the Generate
button reappears on Entries."* Current view only clears `frozen_at`;
without the extension the regeneration flow is broken because
generators refuse to run if matches exist.

### 11.1 View change

Inside `StageUnfreezeView.post()`, still inside the single
`transaction.atomic()` + `_lock_stage_for_write(stage)`:

```python
match_count = Match.objects.filter(stage=stage).count()
Match.objects.filter(stage=stage).delete()
StageRound.objects.filter(stage=stage).delete()
# …existing per-entry frozen_at clear loop…
```

`StageRound` rows must be deleted explicitly: the FK is `Match.stage_round`
(Match → StageRound), so deleting Matches does NOT cascade to StageRound.
Swiss is the only stage type that creates StageRound rows today, but
the cleanup is cheap and keeps the post-unfreeze state consistent for
any future Swiss-like type.

### 11.2 Flash copy change

```
Unfroze {n} entry/entries and removed {m} match{pluralize}.
Regenerate from Entries.
```

When both counts are zero: existing "Nothing to unfreeze" message.
When `n > 0 and m == 0`: "Unfroze {n} entries. Regenerate from
Entries." (no "0 matches" noise).

### 11.3 Template copy change (`unfreeze_confirm.html`)

- Add a row to the warning list: `{{ match_count }} match(es) will
  be deleted, including any results on them.`
- Change the bullet *"After unfreezing, existing fixtures and match
  results stay in place until fixtures are actually regenerated."*
  → *"This will delete {{ match_count }} match(es) and any results
  on them. Regenerate from Entries afterwards."*
- The view's `_context()` method gains a `match_count` key.

### 11.4 Blast radius

This is a destructive change to an existing view. Considerations:

- The view is already behind a GET-confirm page; the extension
  doesn't change the permission surface (still `HostRequiredMixin`).
- Played-match results ARE destroyed. That's the documented
  semantic: unfreeze means "reset this stage to pre-generation."
  Hosts who want to keep results but re-open one match use
  `match_reopen` (#52), a different operation.
- The confirm page already flags high-impact; adding the match
  count makes the destruction explicit before the click.

## 12. Permissions matrix

| Role | GET confirm | POST generate | `entry_list` CTA visible |
| --- | --- | --- | --- |
| Host | 200 | 302 / 200-with-error | ✓ |
| Editor | 403 | 403 | ✗ |
| Viewer | 404 | 404 | ✗ |
| Anon | login redirect | login redirect | ✗ |

Matches `HostRequiredMixin` semantics exactly — no per-view override.

## 13. Tests

### 13.1 New file — `core/tests/test_fixture_generation_views.py`

- **GET confirm per stage type:**
  - RR: renders with correct preconditions (rr_legs set, per-group
    pass/warn/fail). Predicted counts match a locally-computed
    Berger total.
  - SE: renders; predicted match count matches a dry-run
    `_bracket_plan` call.
  - Swiss R1: renders with bye-warn on odd count; R2+ gate
    (existing matches) shows fail row.
- **GET fail state → disabled submit:**
  - RR with `rr_legs=None` → submit `disabled`.
  - SE with `t > bracket_size` → disabled.
  - Swiss with `active==1` → disabled.
- **POST happy path per stage type:**
  - RR: 302 to entry_list, matches created, entries frozen,
    success flash contains the correct match count.
  - SE: same.
  - Swiss R1: same, plus a StageRound row exists.
- **POST error re-render:**
  - Monkeypatch `generate_fixtures` to raise
    `FixtureGenerationError("boom")`. Expect 200, template
    includes "boom", no matches persisted.
- **Permissions:** host 200/302, editor 403, viewer 404, anon login
  redirect (GET and POST each).
- **Regression:** `soccer/tests/test_advance_views.py` — existing
  SE advance tests remain green (no call-site change).

### 13.2 Extension in `core/tests/test_stage_entry_views.py`

- Unfreeze on a stage with N matches + M entries deletes all
  matches; `StageRound` rows for Swiss also deleted.
- Unfreeze on a stage with zero matches still clears `frozen_at`
  (idempotent).
- Flash copy assertions (match count shown, pluralisation
  correct).
- Unfreeze confirm page renders the match count.

### 13.3 Unit tests for helpers

- `_summarise` returns `len(result)` for a `list[Match]` input;
  returns `result.matches.count()` for a `StageRound` input
  (verified against a real Swiss round with an odd-N bye row so
  the bye is counted). Kept separate from the view tests so the
  type branching is unit-covered without a full HTTP round-trip.
- `_build_plan` fixtures for edge cases: RR all-groups-equal vs.
  uneven; SE bracket_size exactly equal to T; Swiss odd N=3.

## 14. Open questions resolved during design

| Q | Resolution |
| --- | --- |
| Does unfreeze delete matches or not? | Yes. Option A locked in §11. |
| Dispatcher shape? | `generate_fixtures(stage, actor=...)` in `soccer/fixtures/__init__.py`; `advance_views` keeps calling `generate_single_elim` directly. |
| View placement? | `core/fixture_generation_views.py`, same convention as `core/auto_seed_views.py`. |
| Terminology? | "Fixtures" for action/aggregate, "matches" for individual rows — the existing codebase convention. |

## 15. Risks / things to watch during implementation

- **SE predicted-count reuse of `_bracket_plan`.** The planner has
  side-effect-free semantics today, but uses helpers like
  `_validate_bracket_plan_inputs`. Confirm that calling it with
  `code_prefix=""` from a view on GET is safe (no DB access, no
  log lines at WARNING). If it logs, wrap the dry-run call or
  factor a pure helper — don't pollute logs on every confirm-page
  render.
- **RR predicted-count formula drift.** The formula
  `sum(rr_legs * n*(n-1)/2)` must stay in sync with any future
  `_berger_pairings_for_group` change. Unit-test the predictor
  against a real generator run across a matrix of
  (rr_legs ∈ {1,2}, n ∈ {2..8}) to pin the invariant.
- **Unfreeze → match delete blast radius.** Destructive. The
  GET-confirm is the safety net; the confirm copy must spell out
  the match count explicitly before any implementation is considered
  complete.
- **StageRound cascade.** Verify in implementation that
  `Match.objects.filter(stage=stage).delete()` does NOT cascade to
  `StageRound` (FK direction is Match → StageRound), and the
  explicit `StageRound.objects.filter(stage=stage).delete()` is
  needed. A test-only Swiss fixture + assert-zero-StageRound
  afterwards catches a regression cheaply.

## 16. As-built deviations + known limits (post-merge)

This section captures decisions made during implementation that
deviate from the original spec, and tech debt deliberately deferred
past merge. Maintained so future readers don't have to reconstruct
"why is X like this" from the commit log.

### 16.1 As-built deviations

- **`stage.get_stage_type_display()` doesn't exist.**
  `core.models.Stage.stage_type` has no `choices=` attribute on the
  field, so Django doesn't generate the display method. The view uses
  a small `_display_stage_type(stage)` helper that does
  `stage.stage_type.replace("_", " ").title()`. Same fallback the
  existing `templates/league/detail.html` already uses.
- **`generate_fixtures` heterogeneous return type kept.** The
  dispatcher returns whatever the per-type generator returns:
  `list[Match]` for RR/SE, `StageRound` for Swiss. The view's
  `_summarise` branches on `isinstance(result, StageRound)`. A clean
  `FixtureGenerationResult` dataclass would be more uniform but
  would change three public generator signatures for one caller —
  not justified at this scale.
- **Two stage-level locks + one per-stage SFU on match writes.**
  The unfreeze view takes a Stage SFU before deleting Match +
  StageRound. The match-write CAS path
  (`soccer.views.commit_match_result_cas`) ALSO takes the same
  Stage SFU before its `.filter(...).update(...)`. This was added
  during round-1 codex review to close a silent-data-loss race
  (editor commits a result; concurrent unfreeze deletes the row;
  editor sees "Saved" but data is gone). The lock is no-op on
  SQLite; production runs Postgres where SFU is real.
- **Defensive RR / SE config-value membership checks.** Both
  `_assert_rr_config` (RR) and `_assert_se_config` (SE) validate
  the leg-count / bracket-size against the supported set BEFORE
  reaching the planner. The DB has CHECK constraints already, but
  the generator-level guard converts `ValueError` → loud
  `FixtureGenerationError` so a corrupted row surfaces visibly
  instead of 500-ing.
- **RR predicted round count formula corrected mid-implementation.**
  The original spec implicitly assumed `n - 1` rounds per leg. For
  odd `n`, Berger-with-phantom-padding actually produces `n`
  rounds (one team sits out per round). Final formula:
  `rr_legs * (n if n % 2 else n - 1)`. The matrix test pins both
  parities.
- **RR preflight enumerates declared groups, not active ones.** The
  generator's `_active_entries_by_group` keys buckets by every
  declared group (including ones with only withdrawn entries) and
  fails on empty buckets. The view's `_build_plan_rr` mirrors that:
  reads `_declared_group_keys(stage)` and counts active per group,
  flagging zero-active declared groups as fail.
- **SE predicted round count derived from emitted specs, not
  `log2(bracket_size)`.** Undersized brackets (e.g. bracket=8 with
  T=2) collapse early rounds via byes; the planner emits `["F"]`
  only. The original `log2` formula would have over-counted.
- **RR league-detail round count derived from match data, not
  `soccer_config.rr_legs`.** Round 3 codex flagged that reading
  the mutable config retroactively shifts the displayed round
  count after a post-freeze admin edit. The fix infers leg count
  from `match_count / (groups × C(n,2))`, accepting only ratios
  in `{1, 2}`.
- **Humanized preconditions copy.** Final pass replaced raw column
  names (`rr_legs`, `se_bracket_size`, `swiss_rounds`) in the
  preconditions table labels and details with prose ("Round-robin
  format", "Bracket size", "Number of Swiss rounds"). The
  generator-name row stays `mono`/muted as log-correlation debug
  info.

### 16.2 Known limits — deliberately deferred

- **`_fixture_summaries_for_league` materializes every Match row
  for the league in Python.** Acceptable at <5k matches per
  league. Could be optimised via SQL aggregates if a tournament
  ever has tens of thousands of matches in one league.
- **`core.league_views._summarise_one` parses `Match.code` to
  bucket SE round labels.** Duplicates the naming convention from
  `soccer/fixtures/single_elim.py::_round_labels`. Will drift if
  code formatting changes. Would benefit from a shared
  classifier exposed from `soccer.fixtures` (similar to the
  `_count_rounds_from_se_specs` helper that's already shared
  between view and league summary internally).
- **`LeagueDetailView` mutates `Stage` instances with ad-hoc
  attrs** (`fixture_summary`, `advance_state`,
  `advance_target_pk`, `advance_target_name`). The pattern is
  hard to reason about; would be cleaner as a per-row view-model
  builder. Not blocking; pre-dates #53.
- **Tests pin literal byte-string copy** (`b"6 matches"`,
  `b"destructive"`, etc.) in several places. Will break on
  harmless wording edits. Would be more robust to assert
  `response.context["plan"]` shape and DOM presence instead.
- **Swiss next-round (R2+) generation has no UI yet.** Tracked as
  a follow-up issue. The `_build_plan_swiss` "No existing
  matches" precondition gates this view to R1 only.
- **Auto-place schedule has no UI yet.** Success flash on
  generation says "coming soon". Tracked as a follow-up issue.

### 16.3 Production-safety regressions caught and fixed mid-flight

These deserve their own entry because they were real
correctness/data-loss bugs that codex review caught between merge
candidates, not abstract tech debt:

- **Unfreeze vs match-write race (silent data loss).** Editor
  saves a result; host concurrently unfreezes; the editor's row
  is wiped, editor sees "Saved" anyway. Fixed by taking a Stage
  SFU at the top of `commit_match_result_cas`'s atomic block,
  serialising with the unfreeze lock. After the fix:
  unfreeze-first → editor's CAS misses → 409.
  Editor-first → unfreeze still destroys (host explicitly chose
  to), but at least the destruction is documented and the editor
  isn't told the save survived.
- **SE invalid bracket_size 500.** A corrupted row with
  `se_bracket_size=3` reached `_bracket_plan` which raised
  `ValueError`; the view only caught `FixtureGenerationError`,
  so the host saw a 500. Fixed by adding the membership check to
  `_assert_se_config` so the generator itself rejects with a
  visible `FixtureGenerationError`.
