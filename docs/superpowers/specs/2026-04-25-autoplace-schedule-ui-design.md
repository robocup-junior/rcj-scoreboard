# Auto-place schedule UI — design

**Issue:** [#55](../../../issues/55) — Auto-place schedule UI
(host-facing trigger)

**Status:** approved; implementation plan pending.

## 1. Problem

The auto-placement service (`soccer.scheduling.autoplace_stage`,
spec [§9](./2026-04-15-rcj-scoreboard-design.md) /
[contract](./2026-04-22-auto-placement-design.md)) is fully shipped
and is invoked once today — from `soccer/advance_views.py:329`, as the
final step of the SE advance pipeline. Every other stage (RR first
round, Swiss round 1, any first-stage SE) leaves the host with no
host-facing way to run auto-placement after fixture generation.

The fixture-generation UI shipped in #53 ends with a flash that says
*"Generated N matches. Next: auto-place the schedule (coming soon)."*
This design picks up that thread: a host-facing confirm-and-run UI
for `autoplace_stage(mode="fill")` on a stage that has matches but no
schedule, with a real predicted-placement preview before the host
commits.

## 2. Scope

### In scope

- A confirm page at
  `/t/<slug>/leagues/<abbrev>/stages/<pk>/autoplace/new/` (GET) that
  shows preconditions + a **dry-run** of the placement algorithm
  (proposed placements + reasons-not-placed).
- POST to the same URL that runs `autoplace_stage(stage,
  mode="fill", actor=request.user)`, catches `ValueError`, and
  redirects to a session-stashed report page.
- A report page at
  `/t/<slug>/leagues/<abbrev>/stages/<pk>/autoplace/report/`
  rendering the per-match placed / unplaced detail (mirrors the
  pattern in `templates/soccer/advance/report.html`).
- A new `predict_autoplace(stage)` function in
  `soccer/scheduling.py` that runs the algorithm in memory and
  returns proposed placements without touching the DB.
- "Auto-place schedule" CTA on `templates/stage_entry/list.html`
  when the stage is frozen + has matches.
- Replace the *"(coming soon)"* tail in the #53 success flash with
  a direct link to the new confirm page.

### Out of scope

- `mode="reset"` UI. The dry-run is fill-only by design; a future
  "Clear and re-place" entry point would call `autoplace_stage`
  with `mode="reset"` and skip the preview.
- Per-match manual placement editor (drag-drop, etc.).
- Multi-stage batch auto-place.
- Live progress indicator during a run. The algorithm is
  seconds-scale; not needed for v1.

## 3. Architecture

### 3.1 Where things live

| Piece | Location | Precedent |
| --- | --- | --- |
| Confirm view (GET + POST) | `core/autoplace_views.py` | `core/fixture_generation_views.py` (#53) |
| Report view (popped session) | `core/autoplace_views.py` | `soccer/advance_views.py:AdvanceReportView` |
| URL routes (`tournament:` namespace) | `core/tournament_urls.py` | fixture-gen routes |
| Confirm template | `templates/stage/autoplace_confirm.html` | `templates/stage/generate_fixtures_confirm.html` |
| Report template | `templates/stage/autoplace_report.html` | `templates/soccer/advance/report.html` |
| Dry-run extraction | `soccer/scheduling.py` | — (new public `predict_autoplace`) |
| Tests | `core/tests/test_autoplace_views.py` + new cases in `soccer/tests/test_scheduling.py` | `core/tests/test_fixture_generation_views.py` |

**Why `core/autoplace_views.py` (not `soccer/`):** matches the
precedent the #53 spec locked in — host-facing chrome lives in the
`tournament:` namespace, and the body calls a soccer service.
Keeping the rule consistent is more valuable than splitting hairs by
feature.

### 3.2 URL routes

Two `path(...)` entries in `core/tournament_urls.py`:

```python
path(
    "leagues/<str:abbrev>/stages/<int:pk>/autoplace/new/",
    autoplace_views.StageAutoplaceView.as_view(),
    name="stage_autoplace_confirm",
),
path(
    "leagues/<str:abbrev>/stages/<int:pk>/autoplace/report/",
    autoplace_views.StageAutoplaceReportView.as_view(),
    name="stage_autoplace_report",
),
```

## 4. Dry-run extraction in `soccer/scheduling.py`

### 4.1 Why

The confirm page's value proposition is *"see exactly which matches
will be placed and which won't, before clicking Run."* That requires
running the same algorithm without writing to the DB. Adding a real
dry-run is preferable to a "preconditions only" preview because the
host can spot fixable gaps (e.g., "match SF1 unplaced because no
ref window covers Sunday afternoon") and act before burning a real
run.

### 4.2 Refactor shape

The algorithm already cleanly separates "plan" from "persist":
`_build_preload`, `_iter_candidates_for_match`, `_pick_referees` are
already pure; only `_place_match` writes to the DB; `state
.add_placement` is the in-memory occupancy update needed by *both*
paths.

```python
@dataclass(frozen=True)
class PlannedPlacement:
    match: Match
    start: datetime.datetime
    venue: Venue
    assignments: list[tuple[Referee, MatchReferee.Role]]


@dataclass
class AutoplaceReport:
    placed_count: int
    unplaced: list[Unplaced]
    placed: list[PlannedPlacement] = field(default_factory=list)  # new
```

`placed` is populated in **both** the real run and the dry run.
Existing callers that only look at `placed_count` / `unplaced`
(notably `soccer/advance_views.py:334-341`) keep working — the new
field defaults to `[]`.

### 4.3 Internal split

```python
def _attempt_match(match, state, n_refs):
    """Pure: candidate sweep + ref pick. Returns
    PlannedPlacement OR Unplaced. No DB writes, no state mutation."""

def _run(stage, *, n_refs, mode, persist, actor):
    """Shared core. When persist=True: holds locks, runs reset step
    if mode='reset', wraps in transaction.atomic + actor_context.
    When persist=False: skips locks/transaction/actor, always 'fill'.
    Iterates matches via _attempt_match, then either persists each
    successful placement or just records it. state.add_placement is
    called for every successful placement in BOTH modes so the next
    iteration's occupancy is correct."""

def autoplace_stage(stage, *, n_referees_per_match=1, mode="fill", actor=None):
    return _run(stage, n_refs=n_referees_per_match, mode=mode,
                persist=True, actor=actor)

def predict_autoplace(stage, *, n_referees_per_match=1):
    """Dry-run. Read-only. Returns AutoplaceReport with .placed
    populated (proposed PlannedPlacements) + .unplaced. Mode is
    implicitly 'fill' — dry-running 'reset' would have to simulate
    reset in memory and is unneeded for the confirm-page use case."""
    return _run(stage, n_refs=n_referees_per_match, mode="fill",
                persist=False, actor=None)
```

### 4.4 Locking + transaction in dry-run

The dry-run path skips:

- `transaction.atomic()` and `actor_context()` — no writes, no audit.
- All `select_for_update()` calls — there's nothing to protect.
- The reset step — `predict_autoplace` is fill-only by design.

It still runs `_build_preload(stage)`, which performs several
tournament-wide reads. Those reads are not serialized against a
concurrent real run on another stage, so the dry-run preview can
race against tournament-wide placement edits. That is fine — the
confirm page is **advisory**, exactly the same model as the
fixture-gen confirm page (`docs/superpowers/specs/
2026-04-24-fixture-generation-ui-design.md` §6.1). The authoritative
check is the POST.

### 4.5 What stays out of `soccer/scheduling.py`

- No formatting helpers — the view layer turns
  `PlannedPlacement` into rows for the template.
- No reason-label dictionary — same reason. Algorithm-only module.

## 5. View — `StageAutoplaceView`

```python
class StageAutoplaceView(HostRequiredMixin, _StageScopedMixin, View):
    template_name = "stage/autoplace_confirm.html"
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
            result = autoplace_stage(stage, mode="fill", actor=request.user)
        except ValueError as exc:
            ctx = self._context()
            ctx["error_message"] = str(exc)
            return render(request, self.template_name, ctx)
        request.session[_session_key(stage)] = (
            _AutoplaceReport.from_result(result).to_session()
        )
        if result.unplaced:
            messages.warning(
                request,
                f"Auto-placed {result.placed_count} match"
                f"{pluralize(result.placed_count, 'es')}; "
                f"{len(result.unplaced)} couldn't be placed.",
            )
        else:
            messages.success(
                request,
                f"Auto-placed {result.placed_count} match"
                f"{pluralize(result.placed_count, 'es')}.",
            )
        return redirect(
            "tournament:stage_autoplace_report",
            slug=self.tournament.slug,
            abbrev=self.get_league().abbrev,
            pk=stage.pk,
        )
```

Key points:

- `http_method_names` strips PUT/PATCH/DELETE/TRACE — same hardening
  as #53.
- `HostRequiredMixin` → editors 403, viewers 404, anon login
  redirect (visibility-first).
- POST catches `ValueError` only (mirrors
  `soccer/advance_views.py:330`). `autoplace_stage` raises
  `ValueError` for: `n_refs < 1`, `stage.league_app != "soccer"`,
  missing `ScheduleTemplate`, `autoplace_enabled=False`, invalid
  timezone, bad `mode`. Programming errors still 500 — same
  posture as #53's `FixtureGenerationError`-only catch.
- No `transaction.atomic()` in the view — `autoplace_stage`
  manages its own transaction.

## 6. View-model — `_AutoplacePlan`

Pure read, built in `core/autoplace_views.py._build_plan(stage)`.

```python
@dataclass
class _AutoplacePlan:
    stage_type_display: str
    pending_match_count: int
    total_match_count: int
    venue_window_count: int
    venue_window_hours: float
    eligible_referee_count: int
    proposed_placed: list[_ProposedRow]
    proposed_unplaced: list[_UnplacedRow]
    preconditions: list[_Precondition]

    @property
    def can_run(self) -> bool:
        return (
            self.pending_match_count > 0
            and all(p.status != _FAIL for p in self.preconditions)
        )
```

`_Precondition` reuses the same `NamedTuple` shape as #53
(`label`, `status` ∈ `_FAIL/_WARN/_OK`, `detail`).

### 6.1 Build flow

1. **Preconditions** (cheap, run first; gates the dry-run):
   - **Stage frozen.** `stage.entries.filter(frozen_at__isnull=False)
     .exists()` — fail otherwise. *"Generate fixtures freezes
     entries; auto-placement runs after generation."*
   - **Stage has matches.** `Match.objects.filter(stage=stage)
     .exists()` — fail otherwise. *"Generate fixtures first."*
   - **`ScheduleTemplate` exists.** `try/except`
     `RelatedObjectDoesNotExist` — fail with the same copy as the
     service-layer `ValueError`.
   - **`autoplace_enabled`.** `template.autoplace_enabled` — fail
     otherwise. *"Enable auto-placement on the schedule template."*
   - **Timezone valid.** `try: zoneinfo.ZoneInfo(tournament.timezone)`
     — fail otherwise.
   - **Venue availability present.** At least one `VenueAvailability`
     row exists for an eligible venue (universal or league-scoped).
     Fail otherwise.
   - **Referee availability present.** `plan
     .eligible_referee_count >= 1`. Fail otherwise.

   `eligible_referee_count` is the count of `Referee` rows that
   are (a) `active=True`, (b) have a `RefereeLeagueEligibility`
   row for `stage.league`, and (c) have at least one
   `RefereeAvailability` window. The same definition feeds the
   summary card and the precondition check, so the two stay
   consistent.

2. **If any precondition is `_FAIL`, skip the dry-run.**
   `proposed_placed = proposed_unplaced = []`. The confirm page
   renders the precondition table + a disabled Run button. Rationale:
   running `_build_preload` against a stage missing core inputs
   produces all-unplaced rows with the same root cause repeated for
   every match — confusing, and wastes DB round-trips. The single
   precondition fail row tells the host what to fix.

3. **Otherwise, run `predict_autoplace(stage)`.** Convert each
   `PlannedPlacement` → `_ProposedRow(match_code, start_iso,
   venue_name, referee_names_csv)`; convert each `Unplaced` →
   `_UnplacedRow(match_code, reason_label, detail_text)`. Reason
   labels are mapped server-side (see §6.3) so pluralization /
   templating logic stays in Python.

### 6.2 `_AutoplaceReport` (session-stashed post-run report)

Mirrors `soccer/advance_views.py:_AdvanceReport`. Lives in
`core/autoplace_views.py`:

```python
@dataclass
class _AutoplaceReport:
    placed_count: int = 0
    unplaced: list[dict] = field(default_factory=list)

    @classmethod
    def from_result(cls, result: AutoplaceReport) -> "_AutoplaceReport":
        return cls(
            placed_count=result.placed_count,
            unplaced=[
                {
                    "match_code": u.match.code,
                    "reason": u.reason.value,
                    "detail": dict(u.detail),
                }
                for u in result.unplaced
            ],
        )

    def to_session(self): ...
    @classmethod
    def from_session(cls, payload): ...
```

Session key: `f"autoplace_report_{stage.pk}"` — same shape as
advance.

### 6.3 Reason-label mapping

Centralised in `core/autoplace_views.py`:

```python
_UNPLACED_REASON_LABELS = {
    UnplacedReason.TEAMS_NOT_RESOLVED.value: "Teams not yet resolved",
    UnplacedReason.NO_VALID_SLOT.value: "No valid venue + time slot",
    UnplacedReason.INSUFFICIENT_REFEREES.value: "Not enough eligible referees",
}
```

For `INSUFFICIENT_REFEREES`, the `detail` dict carries `available`,
`required`, `attempted_start_iso`, `attempted_venue_id`. The
template renders these into a sub-line like *"1 of 2 needed at
Field 3 · 14:00."*

A unit test asserts every `UnplacedReason` member has a label entry,
so adding a new reason fails CI loudly.

## 7. Templates

### 7.1 `templates/stage/autoplace_confirm.html`

Extends `tournament/_base_tournament.html`. Mirrors
`templates/stage/generate_fixtures_confirm.html` so hosts see
consistent confirm-page chrome.

Section order:

1. Breadcrumb: League → Stage → "Auto-place schedule".
2. Heading: `Auto-place schedule — {{ stage.name }}`.
3. Error banner (only on POST-error re-render, when `error_message`
   in context).
4. Summary card (dl-style):
   - Stage type · `{{ plan.stage_type_display }}`
   - Matches to place · `{{ plan.pending_match_count }} /
     {{ plan.total_match_count }}` (unscheduled / total, so a
     partial re-run is legible).
   - Venue availability · `{{ plan.venue_window_count }}
     window{pluralize}, {{ plan.venue_window_hours|floatformat:1 }}
     h total`.
   - Eligible referees · `{{ plan.eligible_referee_count }}`.
5. Preconditions table — same `_FAIL/_WARN/_OK` rendering as #53.
6. **Predicted schedule panel** (only when `can_run` and
   `proposed_placed` non-empty):
   - *"Will place — {{ proposed_placed|length }} match{pluralize}"* —
     table: code, start (formatted in tournament tz), venue, referees
     joined by `,`. Sorted by `start`.
   - *"Won't place — {{ proposed_unplaced|length }} match{pluralize}"*
     (only when non-empty) — table: code, reason label, detail.
7. Form:
   ```html
   <form method="post" action="{% url 'tournament:stage_autoplace_confirm' ... %}">
     {% csrf_token %}
     <button type="submit" class="btn btn-primary"
             {% if not plan.can_run %}disabled{% endif %}>Auto-place</button>
     <a class="btn btn-outline-secondary" href="{% url 'tournament:entry_list' ... %}">Cancel</a>
   </form>
   ```

### 7.2 `templates/stage/autoplace_report.html`

Pops the session payload — same shape as
`templates/soccer/advance/report.html` lines 47-53, just standalone:

1. Breadcrumb + heading.
2. Empty state if no payload (`<a>` back to confirm).
3. Summary panel: *"Placed N match(es). M unplaced."* — pulled
   straight from `report.placed_count` / `len(report.unplaced)`.
4. Unplaced table (only if non-empty): code, reason label, detail
   line. The view passes the `_UNPLACED_REASON_LABELS` dict into
   context so the template doesn't import the enum.
5. Two CTAs: *"Back to entries"* and *"Run again"* (link to autoplace
   confirm). The latter is useful when the host fixed an availability
   gap and wants another pass.

### 7.3 `templates/stage_entry/list.html` — CTA placement

Add to the existing `{% block tournament_actions %}` block,
alongside *"Generate fixtures"* and *"Unfreeze…"*:

```django
{% if can_edit and is_frozen and has_matches %}
  <a class="btn btn-primary"
     href="{% url 'tournament:stage_autoplace_confirm'
                  slug=tournament.slug abbrev=league.abbrev pk=stage.pk %}">
    Auto-place schedule
  </a>
{% endif %}
```

Gating:

- `can_edit` — host-only chrome.
- `is_frozen` — entries are frozen iff fixtures are generated;
  pre-freeze the button is meaningless.
- `has_matches` — new bool the view computes
  (`Match.objects.filter(stage=stage).exists()`). Necessary because
  entries can be frozen with zero matches if a host force-freezes
  through admin (rare but possible). Avoids a CTA that 422s.

`StageEntryListView.get_context_data` gains a `has_matches` key.

**Missing-data states (no venue / no referee availability) are NOT
hidden at the CTA layer.** The host needs to land on the confirm
page to see *which* data is missing. Hiding the CTA would silently
strand the host with no way to act.

### 7.4 Replace #53's "coming soon" flash

`core/fixture_generation_views.py:555-558` currently:

```python
messages.success(
    request,
    f"Generated {match_count} match{pluralize(match_count, 'es')}. "
    f"Next: auto-place the schedule (coming soon).",
)
```

Becomes:

```python
autoplace_url = reverse(
    "tournament:stage_autoplace_confirm",
    kwargs={
        "slug": self.tournament.slug,
        "abbrev": self.get_league().abbrev,
        "pk": stage.pk,
    },
)
messages.success(
    request,
    mark_safe(
        f"Generated {match_count} match{pluralize(match_count, 'es')}. "
        f'<a href="{escape(autoplace_url)}">Auto-place the schedule.</a>'
    ),
)
```

`mark_safe` is needed because Django's messages template uses
`{{ message }}`, which auto-escapes. The URL is `escape()`'d
defensively even though `reverse()` produces safe characters. This
is the only `mark_safe` usage on a flash in the project; documented
inline.

**Verification step before merge:** confirm the messages template
doesn't double-escape. If it does, fall back to plain-text *"Generate
N matches. Auto-place the schedule from the entries page."* and
rely on the entry-list CTA.

## 8. Permissions matrix

| Role  | GET confirm | POST place | GET report | CTA visible |
| ----- | ----------- | ---------- | ---------- | ----------- |
| Host  | 200 | 302 / 200-with-error | 200 (or empty) | ✓ |
| Editor | 403 | 403 | 403 | ✗ |
| Viewer | 404 | 404 | 404 | ✗ |
| Anon  | login redirect | login redirect | login redirect | ✗ |

`HostRequiredMixin` semantics — no per-view override.

## 9. Tests

### 9.1 New file — `core/tests/test_autoplace_views.py`

- **GET confirm — happy path:** stage frozen, has matches, venue +
  ref availability, `autoplace_enabled`. Renders 200; `plan.can_run`
  True; `proposed_placed` non-empty. Submit button NOT `disabled`.
- **GET confirm — each precondition fails individually:** parametrize
  over (no venue avail, no ref avail, `autoplace_enabled=False`,
  missing `ScheduleTemplate` via signal-disabled fixture, invalid
  timezone). Each: matching fail row + Submit `disabled` +
  `proposed_placed == []`. Confirms the "skip dry-run on fail" branch.
- **GET confirm — partial unplaceability:** 4 matches, 2 placeable,
  2 will fail (e.g., placeholder teams). Confirm page renders both
  "Will place" (2 rows) + "Won't place" (2 rows) tables.
- **POST happy path:** matches get `scheduled_start` + `venue` +
  `MatchReferee` rows; redirects to report; session has the report;
  flash is `success`.
- **POST partial:** real run produces N placed + M unplaced; flash
  is `warning` with the right counts; session payload's `unplaced`
  list has length M.
- **POST error:** monkeypatch `autoplace_stage` to raise
  `ValueError("boom")`. Expect 200 (re-render confirm with
  `error_message="boom"`); no DB writes.
- **GET report — payload present:** session has stash; renders
  unplaced table with reason labels; payload is **popped** (second
  GET shows the empty state).
- **GET report — empty:** no payload → empty-state copy + link
  back to confirm.
- **Permissions:** host 200/302; editor 403; viewer 404; anon login
  redirect (GET confirm + POST + GET report each).
- **Direct-POST bypass:** host POSTs without ever loading GET;
  preconditions still re-evaluated server-side because the service
  re-checks. The view's `_build_plan` is advisory.
- **Reason-label completeness:** every `UnplacedReason` enum member
  has an entry in `_UNPLACED_REASON_LABELS`.

### 9.2 New cases in `soccer/tests/test_scheduling.py`

- **`predict_autoplace` parity:** for a happy-path stage,
  `predict_autoplace(stage)` returns the same `placed_count` and
  the same `unplaced` rows as a real `autoplace_stage(stage)`. Run
  dry-run first, then real run on the same DB state — the real
  run's preload sees zero writes from the dry-run, so they should
  agree.
- **`predict_autoplace` writes nothing:** call dry-run, assert zero
  `Match.scheduled_start` set, zero `MatchReferee` rows, zero
  audit-log entries.
- **`predict_autoplace.placed` shape:** each `PlannedPlacement` has
  a `match` matching one of the pending matches, an aware `start`,
  a `venue` from the eligible set, and `len(assignments) ==
  n_referees_per_match`.
- **`predict_autoplace` honors in-memory occupancy:** tournament
  with two pending matches sharing a team; dry-run places match A
  in the early slot, match B in the next slot — verifies
  `state.add_placement` runs in dry-run too.
- **Real run populates `placed`:** existing `AutoplaceReport`
  callers untouched; new regression test asserts a real run
  populates `placed` (so future callers can rely on it).

### 9.3 Existing-test update — `core/tests/test_fixture_generation_views.py`

- Update the post-generate flash assertion: it should no longer
  contain "(coming soon)" but instead an `<a href="...">` to the
  new confirm URL. Test asserts on the resolved URL via `reverse()`,
  not raw substring, so a route rename doesn't silently break.

## 10. Risks / things to watch during implementation

- **`mark_safe` in flash.** Single use site; verified during
  implementation that the messages template doesn't double-escape.
  Fallback: plain-text flash + entry-list CTA.
- **Dry-run cost on confirm GET.** `_build_preload` runs a handful
  of tournament-wide queries (matches, refs, availability). For a
  large event (~1000 matches, ~80 refs), ~5-10 small queries —
  well under 250 ms. No caching needed for v1.
- **Dry-run vs. real-run divergence.** A concurrent edit lands
  between dry-run on GET and real run on POST. The host sees a
  different result than predicted. Same advisory-vs-authoritative
  model as #53; documented.
- **`predict_autoplace` is fill-mode-only.** A future per-match
  clear UI would call `autoplace_stage(mode="reset")` directly and
  skip the preview. Documented in the docstring.
- **Reason-label drift.** Unit test asserts every `UnplacedReason`
  has a label, so a new enum member fails CI loudly.
- **`AutoplaceReport.placed` field addition.** Existing callers
  (advance pipeline, tests) only touch `placed_count` /
  `unplaced`. Adding a defaulted `placed` field is backward-compat;
  pinned with a regression test.
