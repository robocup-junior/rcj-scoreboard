# Swiss next-round UI — design

**Issue:** [#54](../../../issues/54) — Swiss next-round UI (host-triggered
round-by-round advancement)

**Status:** shipped (see §12 "as-built deviations" for the diffs
between this spec and what landed).

## 1. Problem

Swiss stages play one round at a time. After every match in round N is
in a terminal status, the host calls `generate_swiss_round(stage)`
(`soccer/fixtures/swiss.py:26`) again to pair round N+1 from the
current standings. The function is shipped (#22) and battle-tested,
but it has no UI trigger — a host has to drop to the Django shell
between rounds, which is fine for development and untenable for an
event.

This design adds a host-facing confirm-and-generate page reachable
from the per-stage Progress page (`templates/soccer/progress.html`,
served by `soccer.progress_views.StageProgressView`).

It is intentionally separate from #53 (initial fixture generation):

- **Different operational mode.** #53 generates round 1 from the
  static entry roster. #54 generates round N+1 from live standings.
- **Different page.** #53's CTA lives on the Entries page. #54's
  CTA lives on Progress, where the host already is between rounds.
- **Different preconditions.** #53 cares about "no existing matches".
  #54 cares about "round N is complete" and "N+1 ≤ swiss_rounds".

## 2. Scope

### In scope

- A new confirm page at GET
  `/t/<slug>/leagues/<abbrev>/stages/<pk>/rounds/next/confirm/`
  (`tournament:stage_next_round_confirm`).
- POST to
  `/t/<slug>/leagues/<abbrev>/stages/<pk>/rounds/next/`
  (`tournament:stage_next_round`) that calls
  `generate_swiss_round(stage, actor=request.user)`.
- "Generate next round" CTA on `templates/soccer/progress.html`,
  template-only host gate (the page itself stays
  `EditorRequiredMixin`).
- Top-of-standings preview (top 3 by points) on the confirm page.
- Bye-recipient preview on the confirm page when active count is odd.
- Success flash links to the auto-place confirm page (#55).

### Out of scope

- Full pairings preview beyond top-3 standings. The pairings
  computation requires the same DFS the generator runs; a "what
  will be paired" preview can be added later if hosts ask. For now
  the standings tell the host "the round is being paired against
  *these* leaders" without a second algorithm in the view layer.
- Auto-running auto-place after generation. Matches are created
  unscheduled; the success flash includes a one-click link to the
  auto-place confirm page (per #55).
- RR / SE next-round flows. Round-robin and single-elimination
  don't iterate after initial generation; advance-stage (#51)
  handles their lifecycle.
- Manual round-deletion / round-rollback UI.

## 3. Architecture

### 3.1 Where things live

| Piece | Location | Precedent |
| --- | --- | --- |
| View (GET + POST) | `core/swiss_round_views.py` | `core/fixture_generation_views.py` (#53), `core/autoplace_views.py` (#55) |
| URL routes (`tournament:` namespace) | `core/tournament_urls.py` | fixture-gen routes |
| Template | `templates/stage/swiss_next_round_confirm.html` | `templates/stage/generate_fixtures_confirm.html` |
| Planner helpers | beside the view in `core/swiss_round_views.py` | `_build_plan_swiss` in `core/fixture_generation_views.py` |
| Tests | `core/tests/test_swiss_round_views.py` | `core/tests/test_fixture_generation_views.py` |

**Why a new file (not extend `fixture_generation_views.py`).** The
issue is explicit: *"intentionally separate from #53"*. Different
operational mode, different page, different preconditions. A separate
file makes the divergence obvious in code review, keeps the existing
fixture-generation file focused on "first generation", and avoids one
view class growing two reasoning frames.

**Why `core/` (not `soccer/`).** Same convention #53 and #55 lock
in: host-facing chrome lives in the `tournament:` namespace; the
body calls into a soccer service (`generate_swiss_round`). The view
is soccer-coupled today; if a second discipline ever ships a
Swiss-like format, the refactor happens then, not speculatively.

### 3.2 URL routes

The issue prescribes the URL strings literally — confirm has
`/confirm/` in the path, the POST target does not. Two `path(...)`
entries pointing to the same view class:

```python
path(
    "leagues/<str:abbrev>/stages/<int:pk>/rounds/next/confirm/",
    swiss_round_views.StageNextRoundView.as_view(),
    name="stage_next_round_confirm",
),
path(
    "leagues/<str:abbrev>/stages/<int:pk>/rounds/next/",
    swiss_round_views.StageNextRoundView.as_view(),
    name="stage_next_round",
),
```

Both URLs accept both methods at the framework level (Django doesn't
restrict per-URL); template links use the names asymmetrically:
GET-link targets reverse `stage_next_round_confirm`, the form's
`action=` reverses `stage_next_round`. Keeping the URLs distinct
keeps the names readable and matches the issue's literal spec.

## 4. View — `StageNextRoundView`

```python
class StageNextRoundView(HostRequiredMixin, _StageScopedMixin, View):
    """GET renders the confirm plan; POST runs generate_swiss_round.

    Host-only (HostRequiredMixin). Editors 403, viewers/anon 404 via
    visibility-first mixin. PUT/PATCH/DELETE/TRACE are stripped so a
    CSRF'd PUT cannot bypass later precondition checks.
    """

    template_name = "stage/swiss_next_round_confirm.html"
    http_method_names = ["get", "post", "head", "options"]

    # NOTE: this code listing is the original spec sketch. The shipped
    # post() is more elaborate -- it gained server-side precondition
    # re-checking (round-A fix), broader exception handling
    # (ValidationError + IntegrityError, round-1 fix), and an
    # `is None` match-count guard (round-A fix). See the as-built
    # source in core/swiss_round_views.py for the authoritative
    # implementation, and §12.1 for the diff summary.

    def _context(self, plan=None):
        stage = self.get_stage()
        return {
            "tournament": self.tournament,
            "league": self.get_league(),
            "stage": stage,
            "plan": plan if plan is not None else build_next_round_plan(stage),
        }

    def get(self, request, *args, **kwargs):
        return render(request, self.template_name, self._context())

    def post(self, request, *args, **kwargs):
        stage = self.get_stage()
        plan = build_next_round_plan(stage)
        if not plan.can_generate:
            # Server-side precondition re-check (round-A fix). The
            # disabled submit is advisory UI; direct curl POST etc.
            # must still be rejected.
            ctx = self._context(plan=plan)
            ctx["error_message"] = (
                "Submission blocked: see the failing precondition above."
            )
            return render(request, self.template_name, ctx)
        try:
            round_ = generate_swiss_round(stage, actor=request.user)
        except ValidationError as exc:
            # FixtureGenerationError IS-A ValidationError. The
            # unexpected (non-FGE) branch logs at ERROR.
            if not isinstance(exc, FixtureGenerationError):
                logger.error(...)
            ctx = self._context()  # rebuild plan post-rollback
            ctx["error_message"] = first_message_of(exc)
            return render(request, self.template_name, ctx)
        except IntegrityError as exc:
            # DB constraint failure: log, show generic message.
            logger.error(...)
            ctx = self._context()  # rebuild plan post-rollback
            ctx["error_message"] = "A database integrity error ..."
            return render(request, self.template_name, ctx)
        league = self.get_league()
        # Stashed by the generator; ``is None`` (not ``or``) so a
        # legitimate zero-match round does not race-read post-commit.
        stashed_count = getattr(round_, GENERATED_MATCH_COUNT_ATTR, None)
        match_count = stashed_count if stashed_count is not None else round_.matches.count()
        autoplace_url = reverse("tournament:stage_autoplace_confirm", ...)
        messages.success(request, mark_safe(...))
        return redirect("soccer:stage_progress", ...)
```

Key choices:

- **No `transaction.atomic` in the view.** `generate_swiss_round`
  already wraps itself in `transaction.atomic()` + `SELECT FOR
  UPDATE` on the Stage row. A second transaction here would be
  redundant and would shift the lock boundary.
- **`GENERATED_MATCH_COUNT_ATTR` reuse.** The Swiss generator
  stashes a non-persistent count attribute on the returned
  `StageRound` (the attribute name is exported from
  `soccer.fixtures` as a constant — single source of truth across
  the producer and the two view consumers in this codebase). We
  use it directly; fallback to a live count only if the attribute
  is missing (test fakes).
- **Success-flash autoplace link.** `mark_safe` + `escape(url)` —
  same pattern #53's success flash uses for the autoplace link.
- **Plan recomputed on POST error.** ValidationError and
  IntegrityError handlers call `self._context()` with no kwarg so
  the planner re-runs against post-rollback state. The
  precondition-fail short-circuit reuses its already-computed plan
  via `self._context(plan=plan)` (no DB write happened, so the
  plan is current).

### 4.1 `_first_message` re-use

`fixture_generation_views.py` defines `_first_message(exc)` that
extracts the first message from a `FixtureGenerationError`. Two
options:

1. **Lift to shared.** Move to `soccer/fixtures/__init__.py` (or
   `soccer/fixtures/errors.py`) so both views import it.
2. **Duplicate the four-line function.** Each view-file owns its
   own copy.

Pick option 1 during implementation: the function is a one-liner
guarded by an `if`, but having two copies is the kind of lint that
drifts (one gets a tweak, the other doesn't). One source of truth.

## 5. View-model — `_NextRoundPlan`

Built by `build_next_round_plan(stage)` (note: shipped without the
leading underscore so `soccer.progress_views` can import the
canonical "can the next round be generated?" predicate without
crossing a private boundary — see §12.1) in
`core/swiss_round_views.py`. Pure read; no DB writes; safe to call
on every confirm-page render.

```python
@dataclass
class _NextRoundPlan:
    current_round_index: int                # 0 if no rounds yet
    target_round_index: int                 # current + 1
    swiss_rounds_max: int | None            # from soccer_config
    active_entry_count: int
    predicted_match_count: int              # (active + 1) // 2; counts the bye
    bye_recipient_name: str | None          # None when N is even
    top_standings: list[_StandingsLine]     # top 3 active by current standings
    preconditions: list[_Precondition]

    @property
    def can_generate(self) -> bool:
        # As-built uses the literal "fail" rather than a _FAIL constant.
        return all(p.status != "fail" for p in self.preconditions)


class _StandingsLine(NamedTuple):
    rank: int
    team_name: str
    points: int
```

`_Precondition` is the same `NamedTuple` shape used in
`fixture_generation_views.py` — `(label, status, detail)`. Either
import the existing one or re-declare locally; they should stay
identical so the template idioms (`precond-{{ p.status }}`) work
across both confirm pages without duplicate CSS.

### 5.1 Preconditions

Order is fixed. The first `_FAIL` row is the most-actionable
"why not"; later rows still render so the host sees the full state.

| Order | Label | Pass rule | FAIL detail |
| --- | --- | --- | --- |
| 1 | "Stage is Swiss" | `stage.stage_type == STAGE_TYPE_SWISS` | "This action only applies to Swiss stages." |
| 2 | "Number of Swiss rounds" | `soccer_config.swiss_rounds is not None` | "Set how many Swiss rounds the stage should run — edit the stage to choose a number." |
| 3 | "At least 2 active entries" | `active_count >= 2` | "Swiss needs 2+ active teams." |
| 4 | "Round 1 has been generated" | `current_round_index >= 1` | "Generate round 1 from Entries first." |
| 5 | "Previous round complete" | no SCHEDULED matches in round N | `"Round {N} has {M} scheduled match(es) outstanding."` (issue copy) |
| 6 | "Within max rounds" | `target_round_index <= swiss_rounds_max` | `"Round {N+1} exceeds configured max of {swiss_rounds_max}."` (issue copy) |
| 7 | "Bye candidate available" (odd N only) | `_select_bye(...) is not None` | "Every active team has already received a bye; finish the stage early or drop a team." |

Rules 5, 6, and 7 each match a generator-side guard
(`_assert_previous_round_complete`, `_assert_under_max_rounds`,
the `_select_bye is None` branch). The view-side mirror is advisory
UI; the generator re-checks under the row lock on POST.

### 5.2 Helpers reused from `soccer.fixtures.swiss`

- `_select_bye(active_ranked, *, prior_bye_team_ids)` — pure
  function, suitable for direct import.
- `_prior_bye_team_ids(stage)` — pure read; import.

`_active_ranked` from the generator is **not** reused: it takes
`SELECT FOR UPDATE` on `StageEntry` rows and raises consistency
errors. Both are appropriate inside the transaction-bracketed
write path; neither is appropriate on a read-only confirm page.

The view's planner instead uses `soccer.standings.compute(stage)`
(no row lock) plus an in-Python active-entry filter. Risk: the
read may include a stale active-entry view if a withdraw lands
between the `compute` call and the page render — acceptable; the
view is advisory and the generator re-checks. To make this
explicit, expose `_select_bye` and `_prior_bye_team_ids` from
`soccer.fixtures.swiss` (drop the leading underscore on the public
surface, or re-export under a `swiss.predict_*` shim — pick during
implementation).

### 5.3 Predicted match count

`(active + 1) // 2` — counts the bye row when N is odd. Matches the
generator's actual write count (`_dfs_pair` produces `N // 2` pairs,
plus one bye row for odd N).

When `active < 2`, the count is 0 and the corresponding precondition
fails; the field is still rendered as 0 (no special-casing).

### 5.4 Top-3 standings preview

`soccer.standings.compute(stage)` returns rows totally-ordered by
`rank`. Take the first 3 (or all, if fewer); render
`(rank, team.name, points)`. The preview is informational — it tells
the host *who is being paired against whom by current rank*, not
the actual pairings. No DFS, no rematch handling.

When no matches have been scored yet (round 1 just started, no
results entered), `compute` still returns rows (all zeros, ordered
by the deterministic fallback). The preview renders correctly.

## 6. Template — `stage/swiss_next_round_confirm.html`

Extends `tournament/_base_tournament.html`. Section order:

1. Breadcrumb: League → Stage Progress → "Generate next round".
2. Heading: `Generate next round — {{ stage.name }}`.
3. Summary card (dl-style):
   - Stage / Stage type: `{{ stage.name }} · Swiss`
   - Current round: `{{ plan.current_round_index|default:"—" }} of {{ plan.swiss_rounds_max|default:"?" }}`
   - Target round: `{{ plan.target_round_index }}`
   - Active teams: `{{ plan.active_entry_count }}`
   - Matches to create: `{{ plan.predicted_match_count }}`
4. Bye-recipient info alert (only when `plan.bye_recipient_name`):
   *"Odd team count: **{{ name }}** will receive an auto-bye
   (created and auto-completed)."*
5. Top-of-standings panel: ordered list, top 3 rows
   (`#{rank} {team_name} · {points} pt(s)`).
6. Preconditions panel: one `<li>` per check with status icon
   (`precond-{{ p.status }}`), label, and detail.
7. Error banner (only when `error_message` in context — POST-error
   path).
8. Form:
   ```html
   <form method="post" action="{% url 'tournament:stage_next_round' ... %}">
     {% csrf_token %}
     <button type="submit" class="btn btn-primary"
             {% if not plan.can_generate %}disabled{% endif %}>
       Generate round {{ plan.target_round_index }}
     </button>
     <a class="btn btn-outline-secondary" href="{% url 'soccer:stage_progress' ... %}">Cancel</a>
   </form>
   ```

CSS classes (`panel`, `panel-head`, `alert`, `btn`, `mono`, `muted`,
`precond-list`, `precond-{ok|warn|fail}`, `kv`) mirror the existing
`generate_fixtures_confirm.html` and other confirm pages.

## 7. Progress-page CTA

### 7.1 Template change — `templates/soccer/progress.html`

In the existing `{% block tournament_actions %}`, before "Refresh":

```django
{% if is_host and stage.stage_type == "swiss" %}
  <a class="btn btn-primary"
     href="{% url 'tournament:stage_next_round_confirm'
                  slug=tournament.slug abbrev=league.abbrev pk=stage.pk %}">
    Generate next round
  </a>
{% endif %}
```

The link is always clickable when shown. The confirm page surfaces
preconditions; there is no inline disabled-reason on Progress
(per Q2: reason on confirm only).

The string `"swiss"` is the literal value of `STAGE_TYPE_SWISS`
(`soccer/models.py`); the same comparison is already used in
templates that branch on stage type — no template-tag plumbing
needed for a single use site.

### 7.2 View change — `soccer/progress_views.py`

`StageProgressView.get_context_data` adds:

```python
ctx["is_host"] = can_edit_tournament(self.request.user, self.tournament)
```

with `from core.scopes import can_edit_tournament`. The view stays
`EditorRequiredMixin`; this is purely a template flag for chrome.

### 7.3 Why no gate on `stage_rounds.exists()`

Edge case: a host hits the Progress page on a Swiss stage with no
rounds yet. The CTA is visible (rule is "Swiss + host"). Click →
confirm page → "Round 1 has been generated" precondition fails →
submit disabled. The host sees the same explanation any other
direct-URL path produces, no special-casing in chrome.

In practice this configuration is rare: Progress on a no-round
stage is mostly empty (the count header reads "0 of 0 matches").
The CTA is harmless there.

## 8. Permissions matrix

| Role | GET confirm | POST run | Progress CTA visible |
| --- | --- | --- | --- |
| Host | 200 | 302 / 200-with-error | ✓ |
| Editor | 403 | 403 | ✗ |
| Viewer (public tournament) | 403 | 403 | n/a — Progress page is editor-only, viewer never reaches it |
| Viewer (private tournament) | 404 | 404 | n/a |
| Anon (public) | login redirect | login redirect | n/a |
| Anon (private) | 404 | 404 | n/a |

The 404-vs-403 split mirrors `_RoleGuardedMixin.dispatch`'s
visibility-first ordering: private-slug existence must not leak,
so the visibility check (404) runs before authentication. Public
tournaments are visible to everyone, so an authenticated
non-host gets 403. This matches `HostRequiredMixin`'s behavior
on `StageGenerateFixturesView` and other host-only views.

The Progress page itself is `EditorRequiredMixin` — viewer/anon
cannot reach it at all, so the CTA-visibility column for those
roles is moot. The confirm page is `HostRequiredMixin` → editors on
Progress see the page but not the CTA, and direct URL access still
returns 403.

## 9. Tests

### 9.1 New file — `core/tests/test_swiss_round_views.py`

**Confirm page renders:**

- GET on Swiss stage with round 1 complete → 200; plan shows
  `current_round_index=1`, `target_round_index=2`,
  `predicted_match_count=(active+1)//2`; top-3 standings rendered;
  all preconditions OK.
- GET with odd active count → bye-recipient name in info alert;
  matches the lowest-ranked team without a prior bye.
- GET with even active count → no bye alert.

**Disabled preconditions (one test per fail row):**

- Round N has scheduled matches → `"Round {N} has {M} scheduled match"`
  fail row; submit `disabled`.
- swiss_rounds reached → `"Round {N+1} exceeds configured max of
  {swiss_rounds}"` fail row; submit disabled.
- swiss_rounds not set on `soccer_config` → fail row; submit
  disabled.
- active < 2 → fail row; submit disabled.
- No round 1 yet → "Generate round 1 from Entries first" fail row;
  submit disabled.
- All teams have had a bye (odd N, after several rounds) → fail
  row; submit disabled.
- Wrong stage type via tampered URL (RR or SE) → "This action only
  applies to Swiss stages" fail row; submit disabled.

**POST happy path:**

- POST with all preconditions green → 302 to
  `soccer:stage_progress`; new `StageRound` with `index=N+1`;
  correct match count created (paired matches only); success flash
  contains the target round number AND an autoplace link.
- Odd N happy-path POST → an `is_bye=True`, COMPLETED match row is
  created in addition to paired matches; flash count includes it.

**POST error re-render:**

- Monkeypatch `generate_swiss_round` to raise
  `FixtureGenerationError("boom")` → 200; `error_message` in
  context; "boom" rendered in body; no new `StageRound` persists.
- Real-generator race: round-N marked SCHEDULED between GET and
  POST → real generator raises; view re-renders with the actual
  message ("Round N has 1 unplayed match…").

**Permissions:**

- Host: GET 200, POST 302.
- Editor: GET 403, POST 403.
- Viewer (public tournament): GET 403, POST 403.
- Viewer (private tournament): GET 404, POST 404.
- Anon (public): GET → login redirect, POST → login redirect.
- Anon (private): GET 404, POST 404.

### 9.2 CTA visibility — `soccer/tests/test_progress_views.py` (extension)

- Progress as host on Swiss stage → "Generate next round" link present.
- Progress as editor on Swiss stage → CTA absent.
- Progress as host on RR stage → CTA absent.
- Progress as host on SE stage → CTA absent.

### 9.3 Unit tests for `_build_next_round_plan`

Kept distinct from the HTTP tests so the planner is unit-covered
without a request round-trip:

- `current_round_index` derivation: 0 when no rounds, max(index)
  otherwise.
- Bye recipient: lowest-ranked team without a prior bye; `None`
  for even N; `None` (and corresponding fail row) when every
  active team already has a bye.
- Top-3 standings preview equals
  `[(row.rank, row.team.name, row.points) for row in compute(stage)[:3]]`.
- Preconditions list is stable in order (regression guard against
  test churn from rule shuffling).

### 9.4 Edge cases pinned by tests

- Stage with no `soccer_config` row at all → planner emits
  "Number of Swiss rounds" fail row; no 500.
- Cancelled matches in round N do NOT count as outstanding (mirrors
  generator's status filter — only `Match.Status.SCHEDULED` blocks
  advancement).
- Direct URL access on a non-Swiss stage → "Stage is Swiss" fail
  row; no 500.
- `swiss_rounds=1` with round 1 done → "Within max rounds" fail row.
- Frozen state: `generate_swiss_round` calls `freeze_active_entries`
  every round; the view doesn't gate on `is_frozen`. After unfreeze
  (which deletes matches per #53 §11), `current_round_index` resets
  to 0 and the "Round 1" precondition fails — sane fallback.

## 10. Risks / things to watch during implementation

- **Helper visibility in `soccer.fixtures.swiss`.** `_select_bye`
  and `_prior_bye_team_ids` are currently leading-underscore
  private. Importing them across the package boundary is a smell;
  decide during implementation whether to (a) drop the underscore
  on those two specifically, (b) re-export under a
  `swiss.predict_*` shim, or (c) re-implement the logic in the
  planner. (a) is preferred — these are pure read helpers with
  no transaction coupling, and the names already document their
  contract.
- **Top-of-standings preview drift.** If `soccer.standings.compute`
  ever changes its ordering contract, the preview's "first 3 rows"
  meaning shifts. The unit test pinning the preview against
  `compute(stage)[:3]` catches the drift.
- **Bye-preview drift.** If `_select_bye`'s logic changes (e.g.
  ties on past-bye predicate handled differently), the planner's
  preview drifts from the generator's actual choice. The unit test
  must pin the planner's bye selection against an actual generated
  round on the same fixture, not against an independent
  re-implementation.
- **`is_host` flag on Progress.** Adding `can_edit_tournament(...)`
  to `StageProgressView.get_context_data` adds one DB query per
  Progress page render. It's the same predicate #53's chrome
  already calls; cost is acceptable. Pin with the existing
  permissions test.
- **Two URL routes resolving to one view.** Django reverses the
  first-matching name; both names are in scope. The form uses
  `stage_next_round`; templates linking *to* the GET use
  `stage_next_round_confirm`. If a future refactor collapses to
  one URL, both names must stay reverse-able (or all callers
  migrate at once).

## 11. Open questions resolved during design

| Q | Resolution |
| --- | --- |
| Top-of-standings preview content? | Top 3 *teams by current standing + points* — no pairings preview. Pure-read, cheap. |
| Disabled-reason placement? | On the confirm page only. Progress CTA always clickable when shown; symmetric with #53. |
| Success flash autoplace integration? | Link to autoplace confirm page, mirroring #53's flash. "Out of scope" in the issue meant *not coupling the operations*, not hiding the link. |
| New file vs extend `fixture_generation_views.py`? | New file. Issue is explicit on separation; different operational mode. |
| Where does the CTA visibility gate live? | Template-only (chrome). View stays `EditorRequiredMixin`. Direct URL access is host-gated by the confirm view's `HostRequiredMixin`. |

## 12. As-built deviations

This section captures decisions made during implementation that
deviate from the spec above, so a future reader doesn't have to
reconstruct "why is X like this?" from the commit log. Patterned on
the `2026-04-24-fixture-generation-ui-design.md` §16.

### 12.1 As-built deviations from the design

- **`_first_message` was renamed to `first_message_of` and lifted to
  `soccer.fixtures` public surface.** The spec's §4.1 said the helper
  should be lifted but kept its private-prefix name; the as-built
  exports it as `first_message_of` so both `core.fixture_generation_
  views` (#53) and `core.swiss_round_views` (#54) consume the same
  symbol.
- **`_context()` gained an optional `plan` kwarg.** The spec's §6 view
  signature was `def _context(self):`; the as-built is
  `def _context(self, plan=None)`. The kwarg lets the POST short-
  circuit pass the already-computed plan in to avoid a redundant
  `build_next_round_plan` call. The error-rerender paths
  (ValidationError / IntegrityError) intentionally call
  `self._context()` with no kwarg so the planner re-runs against
  post-rollback state — they are not the place where the optimization
  applies.
- **Server-side precondition enforcement on POST was added.** The
  spec's §6.1 said the view's precondition computation on GET was
  "advisory UI" and the generator's own guards were the authority.
  Round-1 codex review caught a HIGH-severity gap: the only
  precondition with no generator-side counterpart is "Round 1 has
  been generated" (the generator happily creates round 1 from any
  blank stage). A direct curl POST to `/rounds/next/` could bypass
  the disabled UI and create round 1 from the next-round endpoint.
  The fix re-runs `build_next_round_plan` at the top of POST and
  short-circuits when `can_generate` is False (commit `758fc69`).
- **Empty StageRound rows are rejected as "previous round complete".**
  The spec's §5.1 precondition table treated "previous round
  complete" as a 2-state predicate (0 outstanding scheduled = ok,
  >0 = fail). Round-1 codex review caught a MEDIUM-severity hole:
  a hand-created or migration-corrupted empty StageRound passes
  the "0 outstanding" check vacuously. The as-built threads a
  3-state `previous_round_status` helper through both the generator
  guard and the planner row, with `state in {"none", "empty",
  "incomplete", "ok"}`. An empty round is rejected with a distinct
  "no matches; appears hand-created" detail.
- **Broader exception handling in POST.** The spec showed a single
  `except FixtureGenerationError as exc:` block. As-built catches
  `ValidationError` (which `FixtureGenerationError` IS-A, so this
  is a strict superset) and `IntegrityError` separately; logs the
  unexpected branches at ERROR with `exc_info=True`; renders a
  generic operator-targeted message for the IntegrityError case so
  schema details never leak to the response.
- **Progress-page CTA is gated on `next_round_actionable`, not
  always shown.** The spec's §7.3 explicitly said "I deliberately
  do NOT gate on `stage.stage_rounds.exists()`" and chose to keep
  the CTA always-clickable when shown, with the host clicking
  through to read the disabled-reason on the confirm page. As-built
  deviates: codex round-1 flagged a tournament-day dead-end click
  path, so the CTA is now hidden when `build_next_round_plan(
  stage).can_generate` is False. The host can still reach the
  confirm page via direct URL (the page itself remains accessible
  to hosts so the disabled-reason is readable), but the CTA chrome
  on Progress no longer leads to a no-op.
- **Top-3 standings preview is filtered to active-only entries.**
  The spec's §5.4 said the preview uses `standings.compute(stage)
  [:3]` unfiltered, intentionally including withdrawn teams.
  Codex round-1 flagged that withdrawn teams in the "going into
  the next round" preview mislead the host. As-built filters to
  active-only; the displayed `rank` stays absolute (a withdrawn
  team that earned rank 2 leaves a #1 → #3 gap, which is the
  correct intent — it earned its position, just won't appear here).
- **`_swiss_stage_with_completed_round_1` lives in `soccer.tests.
  factories` rather than per-test-file.** The spec did not
  prescribe test fixture organisation. Round-2 codex maintainability
  re-review flagged that the helper was duplicated across
  `core/tests/` and `soccer/tests/`. As-built has the canonical
  implementation in `soccer/tests/factories.py` as
  `make_swiss_stage_with_completed_round_1`.
- **`_NextRoundPlan.top_standings_has_results` property added.** Not
  in the spec. UX walkthrough revealed the standings panel rendering
  three zero-point rows on stages with no scored results yet (visual
  noise). As-built adds the property and the template gates the
  panel on it.
- **`_swiss_stage(with_round_1=True)` now seeds completed matches,
  not an empty StageRound.** Test-fixture detail. The spec did not
  cover this. The empty-round guard (commit `50e6697`) made the
  pre-existing seeding scheme break the "previous round complete"
  precondition; the helper was updated alongside the guard.
- **Submit-rejected re-render uses a generic banner, not the
  precondition detail.** Round-2 UX walkthrough found that the
  alert-danger banner on the precondition-rejection POST path
  duplicated the failing precondition's detail (already shown in
  red in the precondition row). As-built uses a generic "Submission
  blocked: see the failing precondition above." that points back to
  the canonical row instead of repeating it. ValidationError /
  IntegrityError paths are unchanged: they still surface the actual
  exception text.
- **CSS additions for `.precond-list`, `.standings-preview`,
  `.btn:disabled`, `.alert-error` (alias of `.alert-danger`) shipped
  as part of #54.** Spec assumed existing theme classes were
  sufficient; UX walkthrough revealed several missing styles
  (precondition rows looked identical to plain bullets; disabled
  buttons lacked the visual affordance).

### 12.2 Known limits — deliberately deferred

- **`select_for_update()` does not pass `of=("self",)`.** Locks the
  joined League row in addition to the Stage row on PostgreSQL.
  Bounded contention in practice; not changed because changing
  `select_for_update` semantics needs Postgres-CI verification that
  this codebase does not yet have. Tracked for the next perf pass.
- **`standings.compute(stage)` is called twice per Swiss Progress
  page render** — once via `run_state.get_stage_run_state(stage)`
  and again via `build_next_round_plan(stage)`. At max scale (256
  teams, ~1024 matches) this is 4 queries instead of 2 plus an
  extra Python sort. Acceptable for the current target scale; a
  follow-up could cache or thread the standings rows through the
  view's context.
- **No concurrency test on Postgres.** `select_for_update` is a
  no-op on SQLite, so no CI test exercises the actual locking. The
  documented serialisation is verified manually but not
  regression-pinned.
- **Round-rollback (let host roll back the most recently generated
  round) is not addressed by #54.** The `previous_round_status`
  helper, the `transaction.atomic` + `SELECT FOR UPDATE` scaffold,
  and the precondition gates are reusable, but `freeze_active_
  entries` has no inverse `unfreeze_active_entries` — that helper
  needs to be written before rollback can ship.
- **All user-facing strings are unprotected by `gettext`.** This is
  consistent with the rest of the codebase; multi-language support
  is a project-wide decision not addressed here.
