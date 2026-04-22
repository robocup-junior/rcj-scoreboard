# Results-entry grid — design

**Issue:** [#28 Results-entry grid (fast bulk lane, keyboard nav, 60s
undo)](https://github.com/mrshu/rcj-scoreboard/issues/28)
**Milestone:** Phase 1 MVP
**Depends on:** #9 (Match model + state machine), #16 (auth/scopes),
#27 (per-match edit form, stepper JS, `commit_match_result` shared
core extracted as part of this issue).
**Spec anchors:** §9.6b fast match-result entry, §10.5 concurrency
model.

## 1. Purpose

Score-table volunteer's on-day cockpit. A filtered grid of
`status=scheduled` matches, one inline mini-form per row, keyboard-
driven rapid completion, with a 60-second "oops I meant 3-2" undo
affordance before entries fall back to the regular edit flow.

Three load-bearing properties:

1. **No page navigation on submit.** The whole point of the grid is
   rapid, keyboard-only entry — a full-page reload per row would
   defeat it.
2. **Per-row optimistic lock.** Each submit is independent; a stale
   row fails alone and leaves the rest of the grid unaffected.
3. **Recoverable last-minute error.** A mistyped result must be
   editable within ~60 seconds without hunting for the match in
   another view.

## 2. Scope

**In scope:**

- `GET /t/<slug>/matches/enter/` — grid page with filter chips
  (league / date / venue), secondary code-jump box in the header.
- `POST /t/<slug>/matches/<code>/result.json` — per-row CAS endpoint
  returning JSON; same `EditorRequiredMixin` + `can_enter_results`
  gate as `/edit/`.
- Vanilla JS module (`static/js/match_results_entry.js`) that
  intercepts row submits, maintains focus flow, and runs the 60-
  second ghost list.
- Extraction of the CAS + auditlog + placeholder-resolution core of
  `MatchEditView._commit_payload` into
  `soccer.services.match_results.commit_match_result(...)` so the new
  JSON view and the existing edit view share one write path.
- Removal of the #27 stopgap dashboard panel ("Enter a result" + the
  code-lookup form + the `recent_scheduled_matches` list). The grid is
  the replacement.
- Left-nav "Matches" item flips to "Enter results" for editors,
  pointing at the grid. Non-editors continue to see it disabled.

**Out of scope (follow-ups / existing issues):**

- Forfeit / cancel / reopen from the grid. Those go through `/edit/`;
  the grid is the common fast path only.
- Public `PATCH` API (#35) — the JSON endpoint shipped here is
  internal, cookie-authenticated, same-origin; it is a stepping
  stone, not the public contract.
- Public schedule / standings views (#30).
- Real-time collaboration signals / websockets.
- Matches with unresolved placeholders are visible but inert — no
  submit button; an "Open" link sends the user to `/edit/`.
- Server-side persistence of the ghost list. It is pure client state;
  a refresh clears it (acceptable — if you refreshed, you've moved on).

## 3. User flow

### 3.1 Landing on the grid

Editor navigates to `/t/<slug>/matches/enter/` (via the left-nav
"Enter results" item, which now lights up for editors). `GET` returns
a page containing:

- A header strip with the page title and a secondary code-jump form
  (a relocation of the removed dashboard panel's `<input name="code">`
  + Go button, targeting the existing
  `DashboardJumpToMatchView` at `POST /t/<slug>/enter-result/`).
- A filter bar: three `<select>`s (league, date, venue) wrapped in a
  `<form method="get">` with a "Filter" submit and a "Clear filters"
  link.
- A table of matches, one row per match. Each submittable row is its
  own tiny `<form class="mre-row">`.
- An initially-empty `<ul id="mre-ghost" aria-live="polite">` below
  the table.

Default filter on first load: `date = today` in the tournament's
timezone, but only when the tournament has at least one match
scheduled today; otherwise no filter is applied (pre-event hosts who
load the grid should see something, not an empty page).

### 3.2 Submitting a row

The user types `home_goals`, Tab, `away_goals`, Enter. JS intercepts:

1. `preventDefault` on the row's submit event.
2. Build body: `{home_goals, away_goals, version}` (read from the
   hidden `<input name="version">` that the template rendered from
   the row's current DB `version`).
3. `fetch(data-submit-url, {method: "POST", headers:
   {"X-CSRFToken": …, "Content-Type": "application/json"}, body:
   JSON.stringify(...)})`.
4. Branch on response (§5).

On HTTP 200 `{"ok": true, ...}`:

- Detach the row from the grid.
- Prepend a ghost-list item: code, `H:A` score, `Edit` link to
  `/t/<slug>/matches/<code>/edit/`, a muted `60s` countdown.
- Start a 60-second client-side timer; on expiry, fade the ghost
  item out and remove it from the DOM.
- If `propagation_failed: true` in the response, decorate the ghost
  item with "⚠ downstream propagation failed".
- Focus the first `input[type=number]` of the next still-present
  row.

On HTTP 409 `{"ok": false, "reason": "conflict", "edit_url":
"...", "current": {...}}`:

- The row stays in the grid, but its inputs are disabled to stop the
  user from typing into a now-stale form.
- The row's status cell shows: "⚠ Updated elsewhere. <a
  href="{edit_url}">Resolve</a>."
- Focus does NOT move — the user needs to see the conflict before
  proceeding.

On HTTP 409 `{"ok": false, "reason": "terminal"}`:

- Same row treatment as conflict — inputs disable, status cell
  explains the match is terminal with a link to the read-only edit
  view.

On HTTP 422 `{"ok": false, "reason": "invalid", "errors": {...}}`:

- Render per-field errors in the status cell.
- Leave focus on the first errored input so the user can correct.

On network failure:

- Status cell: "Network error — try again." Inputs remain editable;
  re-pressing Enter retries the same submit.

### 3.3 Ghost list & 60-second undo

The ghost list sits below the grid. Each entry shows the match code,
the just-saved score, an `Edit` link, and a countdown. Clicking Edit
opens `/edit/` in the same tab — the full form there is pre-filled
with the just-saved values and supports the complete status / forfeit
vocabulary plus 409 UX.

The ghost item removes itself after 60 seconds via a `setTimeout`.
Browser `Page Visibility` API is not consulted — a backgrounded tab
will still see the item disappear after 60s, which matches the spec's
wording that the undo window is strictly wall-clock.

### 3.4 Unresolved-placeholder rows

Matches with `status=scheduled` but `home_team_id is NULL` or
`away_team_id is NULL` (the bracket slot hasn't been populated yet)
render without a `<form>` wrapper. The goals inputs are replaced by
the placeholder labels (e.g. `W(LW#1:01)` / `L(LW#1:01)`) in a muted
style, and a single "Open" link points to `/edit/` so a host can
still force-edit if needed.

## 4. File layout

### New files

- `soccer/services/__init__.py` — empty (confirm not yet present; if
  `soccer/services/` already exists from earlier work, augment only).
- `soccer/services/match_results.py` — `commit_match_result` +
  `CommitResult` dataclass.
- `soccer/views.py` — `MatchResultsEntryView`, `MatchResultJSONView`
  (append to the existing module).
- `templates/soccer/match_results_entry.html` — the grid page.
- `templates/soccer/_match_results_entry_row.html` — one-row partial
  reused by the main template loop (keeps the template tidy and lets
  a future server-rendered-row path drop in without template
  duplication).
- `static/js/match_results_entry.js` — client-side submit interceptor.
- `soccer/tests/test_match_results_entry_view.py`
- `soccer/tests/test_match_result_json_view.py`
- `soccer/tests/test_commit_match_result_service.py`
- (conditional) `soccer/tests/test_match_results_entry_playwright.py`
  — only if Playwright is already a dev dependency of this repo. If
  not, replaced by a weaker assertion on the JS file contents; see
  §8.

### Modified files

- `soccer/urls.py` — add `matches/enter/` and
  `matches/<str:code>/result.json` routes. Keep `enter-result/`.
- `soccer/views.py` — refactor `MatchEditView._commit_payload` to
  delegate to `commit_match_result`. Pure refactor; behaviour
  unchanged.
- `core/tournament_views.py` — `TournamentDashboardView`: drop
  `recent_scheduled_matches`, `results_entry_enabled` context, and the
  `can_enter_results` import it still needed for them. `_BASE_NAV_ITEMS`:
  flip "Matches" from `enabled=False` to `enabled=True`, label "Enter
  results", `url_name="soccer:results_entry"`. The nav visibility-
  gating is done in the template (show disabled stub to non-editors)
  to avoid plumbing user scope through `_nav_items`.
- `templates/tournament/dashboard.html` — remove the
  `{% if results_entry_enabled %}...{% endif %}` block at the top.
  Replace with a small "Enter results →" button that is visible to
  editors only and points at the grid (gated by `can_enter_results`
  added to the dashboard context as a plain boolean).
- `templates/tournament/_base_tournament.html` (or wherever
  `_nav_items` is rendered) — teach the nav template to render
  "Enter results" only when the caller has `can_enter_results`.
- `core/tests/test_tournament_views.py` — delete the three tests
  covering the stopgap panel (recent-scheduled list, editor sees
  panel, jump-to-code POST). The jump-to-code POST test migrates to
  `soccer/tests/test_match_results_entry_view.py` since the jump form
  lives in the grid header now.

### Removed

None. `DashboardJumpToMatchView` is retained — the grid header's
code-jump form POSTs to it unchanged.

## 5. Server-side details

### 5.1 `commit_match_result` (shared service)

```python
@dataclass(frozen=True, slots=True)
class CommitResult:
    status: Literal["ok", "conflict", "invalid"]
    match: Match | None = None           # refreshed row on "ok"
    current: Match | None = None         # server state on "conflict"
    errors: dict[str, list[str]] | None = None  # on "invalid"
    propagation_failed: bool = False     # best-effort downstream log
```

`commit_match_result(match: Match, payload: dict, *, actor: User)
-> CommitResult` contains the existing CAS + shadow-validation +
auditlog + best-effort placeholder-resolution body currently inside
`MatchEditView._commit_payload`. The refactor is behaviour-preserving
for `/edit/`:

- Shadow-instance `_validation_errors()` → on failure returns
  `CommitResult(status="invalid", errors=...)`.
- `Match.objects.filter(pk, version=submitted_version).update(...)`
  inside `transaction.atomic()`. `updated == 0` → returns
  `CommitResult(status="conflict", current=Match.objects.get(pk=...))`.
- `updated == 1` → explicit `LogEntry.objects.log_create(...)` (same
  diff logic as today) + post-commit best-effort
  `resolve_downstream_placeholders(...)` wrapped in `try/except`
  with `propagation_failed` flag set on the returned `CommitResult`.

The `payload` argument is the same shape `MatchEditView` already
builds via `_build_payload` — including `version = F("version") + 1`
and `updated_at = timezone.now()`. The caller is responsible for
constructing it (including auto-points via `Match.auto_points_for`);
the service does not know or care about statuses.

`MatchEditView._commit_payload` becomes a thin wrapper: build the
payload, call `commit_match_result`, map `CommitResult` back to the
existing HTML responses (success redirect, form-error re-render,
conflict re-render). The only observable change is that
`propagation_failed` now rides on `CommitResult` instead of being
inferred from flash-message side effects inside the block — the
existing warning `messages.warning(...)` still fires, driven by the
flag.

### 5.2 `MatchResultJSONView`

POST-only. Extends `EditorRequiredMixin, View`. Order of operations:

1. Resolve `match` via `get_object_or_404(Match, stage__league__
   tournament=self.tournament, code=self.kwargs["code"])`.
2. If `match.status in TERMINAL_STATUSES` → return JSON
   `{"ok": false, "reason": "terminal", "edit_url": ...}`, HTTP 409.
   (A legitimate-looking result for a terminal match never wins a
   race.)
3. Parse body: `Content-Type: application/json` →
   `json.loads(request.body)`; otherwise read `request.POST`.
   Required keys: `home_goals`, `away_goals`, `version`. Optional:
   `comment`. Unknown keys silently ignored.
4. Validate types inline:
   - `home_goals`, `away_goals`: integer ≥ 0. Otherwise the view
     returns `{"ok": false, "reason": "invalid", "errors": {...}}`,
     HTTP 422.
   - `version`: integer ≥ 0. Malformed → 422 with
     `errors = {"version": ["invalid"]}`. (Not a conflict — a missing
     version is a bug in the caller, not a race.)
5. Build the payload directly (no `MatchResultForm`):
   - `status = Match.Status.COMPLETED` (hard-coded — the fast path).
   - `home_points, away_points = Match.auto_points_for(hg, ag,
     self.tournament)`.
   - `reported_by = request.user`, `reported_at = timezone.now()`.
   - `comment = (body.get("comment") or "").strip()`.
   - `version = F("version") + 1`, `updated_at = timezone.now()`.
6. Call `commit_match_result(match, payload, actor=request.user)`.
7. Serialise:
   - `ok` →
     ```json
     {
       "ok": true,
       "code": "...",
       "home_goals": n, "away_goals": n,
       "home_points": n, "away_points": n,
       "version": n,
       "propagation_failed": false
     }
     ```
     HTTP 200.
   - `conflict` →
     ```json
     {
       "ok": false, "reason": "conflict",
       "edit_url": "/t/<slug>/matches/<code>/edit/",
       "current": {
         "status": "...", "home_goals": n|null, "away_goals": n|null,
         "version": n
       }
     }
     ```
     HTTP 409.
   - `invalid` →
     ```json
     {"ok": false, "reason": "invalid", "errors": {...}}
     ```
     HTTP 422.

CSRF: Django's `CsrfViewMiddleware` checks the `X-CSRFToken` header
against the `csrftoken` cookie on `POST`; no `@csrf_exempt`.

### 5.3 `MatchResultsEntryView`

GET-only. Extends `EditorRequiredMixin, TemplateView`. Context
building:

```python
queryset = (
    Match.objects
    .filter(stage__league__tournament=self.tournament,
            status=Match.Status.SCHEDULED)
    .select_related("home_team", "away_team", "venue",
                    "stage__league")
    .order_by("scheduled_start", "stage__order", "sequence")
)
```

Filter parsing (each step tolerant — unknown values are silently
dropped, not 400):

- `league` — string; filter `stage__league__abbrev=value`.
  Invalid abbrev → no rows; the "League" select still renders the
  user's value so they see it's the filter that emptied the grid.
- `date` — `YYYY-MM-DD`; parsed via `datetime.date.fromisoformat`.
  Filter `scheduled_start__date=parsed` in `self.tournament.timezone`
  (use `django.utils.timezone.make_aware` + a day-range `__gte/__lt`
  filter to avoid implicit TZ-naive date comparisons).
  Parse error → drop.
- `venue` — integer id; filter `venue_id=parsed`. Parse error → drop.

Default `date = today(tournament.tz)` is applied *only* when the
unfiltered queryset contains at least one match on that date. The
check runs cheaply as `queryset.filter(<today-range>).exists()`; if
`False`, no date filter is added.

Filter choice lists exposed to the template:

- `leagues`: `self.tournament.leagues.order_by("order", "name")`.
- `venues`: `self.tournament.venues.order_by("name")` (plus `"All
  venues"`).
- `available_dates`: distinct `scheduled_start__date` values in the
  full scheduled queryset, sorted — so the date `<select>` offers
  only dates that actually have matches (usability).

Row rendering: `is_submittable = match.home_team_id is not None and
match.away_team_id is not None`.

## 6. Template layout

### 6.1 `templates/soccer/match_results_entry.html`

Extends `base.html`. Blocks:

- `{% block main_head %}` — page title "Enter results", secondary
  code-jump form (reuse the existing dashboard stopgap's markup,
  minimally restyled).
- `{% block content %}`:
  - `<section class="panel">` wrapping the filter `<form method="get">`
    and a "Clear filters" link when any filter is active.
  - `<section class="panel">` wrapping the results `<table>`.
    Iterate `rows` and `{% include
    "soccer/_match_results_entry_row.html" with m=m %}`.
  - `<ul id="mre-ghost" class="mre-ghost" aria-live="polite">` —
    initially empty.
  - Empty-state copy if `rows` is empty.
  - `<script src="{% static 'js/match_stepper.js' %}" defer></script>`
    (reused from `/edit/`).
  - `<script src="{% static 'js/match_results_entry.js' %}"
    defer></script>`.

### 6.2 `templates/soccer/_match_results_entry_row.html`

One `<tr>` per match. When `m.is_submittable`:

```html
<tr class="mre-tr">
  <th scope="row"><span class="lg-code">{{ m.code }}</span></th>
  <td class="mre-league"><small>{{ m.stage.league.abbrev }}</small></td>
  <td class="mre-home">
    {{ m.home_team.name }} {{ m.home_team.country_flag }}
  </td>
  <td>
    <form class="mre-row"
          data-code="{{ m.code }}"
          data-version="{{ m.version }}"
          data-submit-url="{% url 'soccer:match_result_json'
                              slug=tournament.slug code=m.code %}"
          data-edit-url="{% url 'soccer:match_edit'
                            slug=tournament.slug code=m.code %}">
      <div class="input-group input-group-lg match-stepper">
        <button type="button" class="btn btn-outline-secondary js-stepper-dec">−</button>
        <input type="number" inputmode="numeric" min="0" name="home_goals"
               class="form-control match-stepper-input" required>
        <button type="button" class="btn btn-outline-secondary js-stepper-inc">+</button>
      </div>
      <span class="mre-sep">:</span>
      <div class="input-group input-group-lg match-stepper">
        <button type="button" class="btn btn-outline-secondary js-stepper-dec">−</button>
        <input type="number" inputmode="numeric" min="0" name="away_goals"
               class="form-control match-stepper-input" required>
        <button type="button" class="btn btn-outline-secondary js-stepper-inc">+</button>
      </div>
      <input type="hidden" name="version" value="{{ m.version }}">
      <button type="submit" class="btn btn-primary">Save</button>
    </form>
  </td>
  <td class="mre-away">
    {{ m.away_team.country_flag }} {{ m.away_team.name }}
  </td>
  <td class="mre-meta">
    <small class="text-muted">
      {{ m.scheduled_start|date:"H:i"|default:"TBA" }}
      · {{ m.venue.name|default:"—" }}
    </small>
  </td>
  <td class="mre-status" role="status"></td>
</tr>
```

When `not m.is_submittable`, the form wrapper is omitted and the
goals cells are replaced with `<td class="mre-placeholder muted">
{{ m.home_placeholder }}</td>` / `{{ m.away_placeholder }}`, and the
last cell renders `<a href="{% url 'soccer:match_edit' ... %}">Open</a>`.

## 7. Client JS (`static/js/match_results_entry.js`)

Single IIFE, no frameworks. Reuses `match_stepper.js` for the
`+`/`−` button wiring already present on `.match-stepper`.

Responsibilities:

1. **Submit interception.** `document.querySelectorAll(".mre-row")
   .forEach(row => row.addEventListener("submit", onSubmit))`. Inside
   `onSubmit`: `event.preventDefault()`; read `data-submit-url`,
   `data-version`; gather `home_goals`, `away_goals` from inputs;
   fetch; branch on response.
2. **Enter-moves-next.** One delegated `keydown` handler on the table:
   - `key === "Enter"` inside `input[type=number]` → prevent default,
     `form.requestSubmit()`.
   - `key === "Tab"` is left alone — the browser's natural tab order
     (home_goals → away_goals → Save button) works as-is.
3. **Success.** `row.remove()`; ghost item prepended with the saved
   values and a 60-second `setTimeout` cleanup. Focus first
   `.match-stepper-input` of the next `.mre-tr form.mre-row` in the
   table.
4. **Conflict / terminal.** Disable row inputs, show inline status
   message + link to `data-edit-url` (conflict) or the server's
   `edit_url` (terminal). Leave focus on the row.
5. **Invalid.** Render per-field messages in the status cell. Leave
   focus on the first errored input.
6. **Network error.** Status cell message, no DOM changes, retry on
   next submit.

CSRF token is read from the `csrftoken` cookie (Django's default) and
sent as `X-CSRFToken`. The row `<form>` deliberately omits
`{% csrf_token %}` — the grid has no no-JS submit path (see §10), so
the hidden token input would be unused and misleading.

## 8. Tests

### 8.1 Grid view (GET) — `test_match_results_entry_view.py`

1. `test_get_renders_grid_for_editor` — 200; rows include
   `data-version` and `data-submit-url`; stepper inputs present.
2. `test_get_non_editor_forbidden` — anon + public → login redirect;
   anon + private → 404; member but not editor → 403.
3. `test_default_date_filter_applies_when_today_has_matches`.
4. `test_default_date_filter_skipped_when_today_empty`.
5. `test_filter_by_league_abbrev`.
6. `test_filter_by_venue_id`.
7. `test_filter_by_date_iso` — valid date narrows; invalid string
   silently ignored.
8. `test_unresolved_placeholder_row_readonly` — no form wrapper;
   placeholder labels and `Open` link.
9. `test_terminal_matches_excluded` — completed / cancelled /
   withdrawn_forfeit never appear.
10. `test_empty_state` — empty filter set → empty-state copy.
11. `test_jump_to_code_from_grid_header` — POST to the existing
    `soccer:dashboard_jump_to_match` endpoint with a code in-tournament
    → 302 to `/edit/`; unknown code → flash + redirect back to grid.
    (This replaces the removed dashboard-stopgap test.)

### 8.2 JSON endpoint (POST) — `test_match_result_json_view.py`

12. `test_happy_submit_json_returns_200_and_bumps_version`.
13. `test_happy_submit_form_encoded` — Content-Type
    `application/x-www-form-urlencoded` also accepted.
14. `test_placeholder_resolution_runs_on_completion` — downstream
    match populated; response `propagation_failed: false`.
15. `test_propagation_failure_still_commits` — resolver patched to
    raise; response `ok: true, propagation_failed: true`; match row
    committed.
16. `test_stale_version_returns_409_conflict` — JSON body `{ok: false,
    reason: "conflict", edit_url, current}`; DB unchanged.
17. `test_terminal_match_returns_409_terminal` — already-cancelled
    match; body `{ok: false, reason: "terminal", edit_url}`.
18. `test_invalid_goals_returns_422` — negative / missing / non-int
    goals → 422 with per-field errors.
19. `test_non_editor_forbidden_json` — anon/non-editor responses are
    consistent with `EditorRequiredMixin`; no JSON body leaks row
    state.
20. `test_csrf_required` — missing `X-CSRFToken` → 403 from
    middleware.
21. `test_optimistic_lock_race_simulation` — two sequential calls with
    the same `version` → exactly one `ok`, the other `conflict`; no
    double-apply.

### 8.3 Shared service — `test_commit_match_result_service.py`

22. `test_commit_ok_bumps_version_and_writes_auditlog`.
23. `test_commit_conflict_returns_current_without_writing`.
24. `test_commit_invalid_returns_errors_without_writing`.
25. (Post-refactor sanity — no new test.) Existing
    `soccer/tests/test_match_edit_view.py` runs green unchanged.

### 8.4 Keyboard / E2E

26. Conditional Playwright integration test — opens the grid, types
    10 simulated rows in 30 seconds, asserts row vanish + ghost
    appearance + next-row focus + 60s ghost expiry + `Edit` link
    leads to a pre-filled `/edit/` page. Gated behind env var
    `PLAYWRIGHT_E2E=1`; only added if Playwright is already a dev
    dependency in this repo. If Playwright is not present, this item
    is replaced by:
    - A unit-level assertion on the JS file text that verifies the
      event-wiring strings exist (submit listener, Enter handler,
      60s timeout, focus call). Weak but cheap.
    - A paragraph in the PR description describing a manual QA pass
      (10 rows, Enter keypress flow, ghost `Edit` link).

### 8.5 Dashboard cleanup

27. `core/tests/test_tournament_views.py` — remove
    `test_editor_sees_recent_scheduled_matches` and the other two
    stopgap-panel tests. Add a small test confirming the "Enter
    results" CTA link is present for editors and absent for non-
    editors.

## 9. Concurrency & correctness notes

- Per-row CAS is structurally identical to `/edit/`; the same
  guarantees apply (`MatchEditView` round-1 and round-2 defence
  carries over because it's the same service function).
- Two editors completing different rows in the grid never race each
  other — distinct match rows.
- Two editors completing the same row: one wins, the other's row
  displays the conflict notice with an "Resolve" link to `/edit/`
  where the full side-by-side UX handles the merge.
- A third editor reopening a match (via `/edit/` today; #29
  endpoint later) would flip it out of `scheduled`: the grid will no
  longer render the row on next refresh, but an in-flight grid session
  will 409 at submit time — correct.
- The ghost list is not a distributed structure. Two editors will
  each see their own ghost items; neither sees the other's. The 60s
  window is strictly per-client.
- `reported_by` is `request.user` regardless of submit path
  (form or JSON). The JSON path does not let a client override it.

## 10. Non-goals / explicit decisions

- **No HTMX.** Consistent with #27's non-goal. The interception JS is
  ~100 lines of plain DOM + fetch; HTMX's swap model does not
  simplify the 60s ghost list or focus-to-next-row.
- **No progressive enhancement of the row forms.** Without JS, the
  per-row Save buttons do nothing. A `<noscript>` block at the top
  of the grid directs the reader to `/edit/` for any match (via a
  link on each row's scheduled-time cell that points at the match's
  edit URL). The grid page as a whole remains readable without JS;
  the inline entry affordance does not.
- **No bulk POST endpoint.** Spec-level decision (§9.6b). The JSON
  endpoint is per-row; atomicity is per-row.
- **No points override UI in the grid.** Points are auto-computed
  (completed only). Overrides happen in Django admin or via `/edit/`
  (which already offers the full vocabulary).
- **No status dropdown in the grid.** Only `completed` is reachable
  from the JSON endpoint. Forfeit / cancel / reopen go through
  `/edit/`.
- **Ghost list is client-only.** No server persistence; a refresh
  clears it. The `Edit` link continues to work against `/edit/` for
  the full Match lifetime.
- **No real-time updates.** The grid does not poll. An editor working
  for ten minutes continues to show matches that another editor has
  already completed; the 409 flow catches the collision at submit
  time — correct and simple.

## 11. Open questions

None load-bearing. The Playwright-or-not decision for §8.4 is made
during implementation Task 1 (dependency check).
