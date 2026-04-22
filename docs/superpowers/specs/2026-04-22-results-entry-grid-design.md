# Results-entry grid — design

**Issue:** [#28 Results-entry grid (fast bulk lane, keyboard nav, 60s
undo)](https://github.com/mrshu/rcj-scoreboard/issues/28)
**Milestone:** Phase 1 MVP
**Depends on:** #9, #16, #27.
**Spec anchor:** §9.6b.

## 1. Purpose

A filtered grid of `status=scheduled` matches at
`/t/<slug>/matches/enter/` with per-row inline mini-forms. Submit is
keyboard-driven, stays on the page, and each entry joins a 60-second
client-side "ghost list" from which the user can jump to the full
`/edit/` page if they mistyped.

## 2. Scope

- `GET /t/<slug>/matches/enter/` — grid page with filter chips
  (league / date / venue) and a secondary code-jump box in the header.
- `POST /t/<slug>/matches/<code>/result.json` — per-row CAS endpoint
  returning JSON. Completes matches only (status=`completed`).
- `static/js/match_results_entry.js` — submit interceptor, 60s ghost
  list, Enter → submit + focus next row.
- Remove the #27 stopgap "Enter a result" panel from the tournament
  dashboard; add a small "Enter results →" button visible to editors
  that points at the grid. Re-home the code-jump `<input>` into the
  grid header (posting to the existing `soccer:dashboard_jump_to_match`).

**Out of scope:** forfeit / cancel / reopen in the grid (those go
through `/edit/`); public `PATCH` API (#35); public views (#30);
real-time updates; nav rewiring; server-side ghost persistence.

## 3. User flow

1. Editor lands on the grid. Default filter: `date = today` in the
   tournament timezone. Clearable.
2. User types home goals, Tab, away goals, Enter. JS intercepts,
   `fetch`es the row's `data-submit-url` with
   `{home_goals, away_goals, version}`, CSRF from cookie as
   `X-CSRFToken`.
3. On **200 ok** → row detaches; a ghost item prepends to the ghost
   list (code, score, `Edit` link to `/edit/`, 60s countdown); focus
   moves to the next row's first goals input. Ghost item removes
   itself after 60 s via `setTimeout`.
4. On **409 conflict** or **409 terminal** → row inputs disable; a
   status cell appears: "Updated elsewhere. [Resolve](/edit/)" /
   "Match is {status}. [Open](/edit/)".
5. On **422 invalid** → inline per-field messages in the status cell;
   focus on first errored input.
6. On **network error** → status cell says "Network error — try
   again."; inputs stay editable.

Matches with unresolved placeholders (no `home_team` / `away_team`)
render inert: the goals cells show the placeholder label, and the
last cell is an `Open` link to `/edit/`.

## 4. Server

### 4.1 `MatchResultsEntryView` (GET)

`EditorRequiredMixin, TemplateView`. Builds rows:

```python
qs = (Match.objects
      .filter(stage__league__tournament=self.tournament,
              status=Match.Status.SCHEDULED)
      .select_related("home_team", "away_team", "venue",
                      "stage__league")
      .order_by("scheduled_start", "stage__order", "sequence"))
```

Query-string filters, each silently dropped if malformed:

- `league=<abbrev>` → `stage__league__abbrev=`
- `date=YYYY-MM-DD` → day range in `self.tournament.timezone`
- `venue=<id>` → `venue_id=`

Default: `date=today(tournament.tz)` when the URL has no `date` key.
A "Clear filters" link is rendered when any filter is active.

Choice data:
- `leagues = self.tournament.leagues.order_by("order", "name")`
- `venues = self.tournament.venues.order_by("name")`
- (Date is a plain `<input type="date">` — no distinct-date list.)

Each row gets `is_submittable = bool(m.home_team_id and m.away_team_id)`.

### 4.2 `MatchResultJSONView` (POST)

`EditorRequiredMixin, View`. POST only.

1. Resolve match; 404 if not in this tournament.
2. If `match.status in TERMINAL_STATUSES` →
   `{"ok": false, "reason": "terminal", "edit_url": "..."}`, 409.
3. Parse body: `application/json` preferred, form-encoded accepted.
   Required: `home_goals` (int ≥ 0), `away_goals` (int ≥ 0),
   `version` (int ≥ 0). Optional: `comment` (≤ 2000 chars, trimmed).
   Any type error → `{"ok": false, "reason": "invalid",
   "errors": {...}}`, 422.
4. Build the completion payload directly (no `MatchResultForm`):
   `status = COMPLETED`, `home_points, away_points =
   Match.auto_points_for(hg, ag, tournament)`, `reported_by =
   request.user`, `reported_at = timezone.now()`, `version =
   F("version") + 1`, `updated_at = timezone.now()`.
5. Shadow-validate: `copy.copy(match)`, apply payload, run
   `shadow._validation_errors()`. Non-empty → 422 with
   `errors` mirroring the model's dict.
6. CAS inside `transaction.atomic()`:
   `Match.objects.filter(pk, version=submitted_version).update(**payload)`.
   `updated == 0` → refresh the row and return 409 conflict with
   `{edit_url, current: {status, home_goals, away_goals, version}}`.
   `updated == 1` → `refresh_from_db()`, emit the same explicit
   `LogEntry.objects.log_create(...)` diff that `MatchEditView` uses
   today. (Duplicated by intent; see §6.)
7. Outside the transaction, best-effort
   `resolve_downstream_placeholders(match, actor=request.user)` in
   its own `try/except` — on failure, log + include
   `"propagation_failed": true` in the success response.
8. Success body:
   ```json
   {"ok": true, "code": "...",
    "home_goals": n, "away_goals": n,
    "home_points": n, "away_points": n,
    "version": n, "propagation_failed": false}
   ```
   HTTP 200.

CSRF: Django's middleware checks `X-CSRFToken` against the cookie; no
`@csrf_exempt`.

## 5. Template + JS

### 5.1 `templates/soccer/match_results_entry.html`

Extends `base.html`. One page, no partial. Structure:

- Header strip: title + secondary code-jump form (reuses the existing
  `soccer:dashboard_jump_to_match` POST; minimal markup lift from the
  removed dashboard panel).
- Filter `<form method="get">` with three `<select>`s + Filter button
  + conditional "Clear filters" link.
- A `<table>` iterating rows. Submittable rows carry:
  ```html
  <form class="mre-row"
        data-submit-url="{% url 'soccer:match_result_json'
                             slug=tournament.slug code=m.code %}"
        data-edit-url="{% url 'soccer:match_edit'
                           slug=tournament.slug code=m.code %}">
    {# two .match-stepper input groups, reusing /edit/'s markup #}
    <input type="hidden" name="version" value="{{ m.version }}">
    <button type="submit">Save</button>
  </form>
  <td class="mre-status" role="status"></td>
  ```
  Non-submittable rows drop the form entirely and show placeholder
  labels + an `Open` link.
- `<ul id="mre-ghost" aria-live="polite">` (empty initially).
- Empty-state block when `rows` is empty.
- `<noscript>` banner at the top directing the user to `/edit/` for
  any row (the inline Save buttons do nothing without JS).
- `<script src="{% static 'js/match_stepper.js' %}" defer></script>`
- `<script src="{% static 'js/match_results_entry.js' %}" defer>`

The row `<form>` does **not** render `{% csrf_token %}` — the grid
has no no-JS submit path and a rendered token would be dead HTML.

### 5.2 `static/js/match_results_entry.js`

Single IIFE. Reads the CSRF cookie once. For each `form.mre-row`:

- `submit` listener → `preventDefault`, collect `home_goals`,
  `away_goals`, `version`, POST JSON to `data-submit-url` with
  `X-CSRFToken`. Branch by `response.status` + JSON body:
  - 200 → detach row, prepend ghost item (60 s `setTimeout` removes
    it), focus next `.mre-row input[type=number]`.
  - 409 → disable inputs, fill `.mre-status` with the appropriate
    message + link.
  - 422 → render field errors in `.mre-status`; focus first errored
    input.
  - network error → status cell message only.
- Delegated `keydown` on the table: `Enter` inside
  `input[type=number]` → `preventDefault` + `form.requestSubmit()`.
  Tab is left to the browser.

`.match-stepper` reuses `static/js/match_stepper.js` unchanged.

## 6. Duplication vs. extraction

The JSON view re-runs the same CAS + shadow-validation + auditlog +
best-effort-propagation pipeline that `MatchEditView._commit_payload`
runs today. We **do not** extract a shared service in this issue —
the pipeline is ~40 lines, the two callers differ in payload
construction and response shape, and premature extraction would add a
dataclass + an indirection for no current win. If a third caller
appears (public `PATCH` in #35 is the likely candidate) we extract
then.

Drift risk is contained: both paths call the same model primitives
(`auto_points_for`, `_validation_errors`, the CAS pattern,
`LogEntry.log_create`, `resolve_downstream_placeholders`). A
change to any of those touches both call sites equally.

## 7. Files

**New**
- `soccer/views.py` — append `MatchResultsEntryView`,
  `MatchResultJSONView`.
- `templates/soccer/match_results_entry.html`
- `static/js/match_results_entry.js`
- `soccer/tests/test_match_results_entry.py`

**Modified**
- `soccer/urls.py` — add `matches/enter/` and
  `matches/<str:code>/result.json`.
- `core/tournament_views.py` — drop `recent_scheduled_matches` /
  `results_entry_enabled` context; add `can_enter_results` boolean.
- `templates/tournament/dashboard.html` — remove stopgap panel; add
  one "Enter results →" button for editors.
- `core/tests/test_tournament_views.py` — delete the three stopgap
  tests; add a one-liner asserting the new button's visibility.

## 8. Tests (`soccer/tests/test_match_results_entry.py`)

Grid view:
1. `test_get_renders_grid_for_editor` — rows have `data-submit-url`,
   hidden `version`, stepper inputs; placeholder rows rendered inert
   with `Open` link; terminal matches excluded.
2. `test_permissions` — anon/public → login redirect; anon/private →
   404; member-not-editor → 403.
3. `test_filters` — `?league=`, `?venue=`, `?date=`, and an invalid
   `?date=bogus` all round-trip correctly (invalid silently dropped).
4. `test_default_date_today`.
5. `test_empty_state_and_jump_to_code` — empty filter set shows
   empty-state copy; a POST to `soccer:dashboard_jump_to_match` with
   a valid code redirects to `/edit/`; unknown code flashes + returns.

JSON endpoint:
6. `test_happy_submit` — 200; fields + version bumped; auditlog entry
   written.
7. `test_stale_version_returns_409` — body shape correct; DB
   unchanged.
8. `test_terminal_returns_409_terminal`.
9. `test_invalid_input` — negative / missing / non-int goals → 422
   with per-field errors (parametrised).
10. `test_propagation_failure_still_commits` — resolver patched to
    raise; response `ok: true, propagation_failed: true`; match row
    committed.
11. `test_permissions_json` — non-editor → 302/403/404 consistent
    with `EditorRequiredMixin`; missing CSRF → 403.

JS:
12. `test_results_entry_js_wiring` — read
    `static/js/match_results_entry.js` and assert presence of the
    submit listener, CSRF header, the `60000` timeout, and a
    next-row focus call. Cheap, decisive, flags regressions in the
    file shape.

Manual QA noted in the PR description: 10 rows typed with
Enter-submit in <30s; ghost `Edit` link lands on a pre-filled
`/edit/`; ghost item disappears after 60 s.

## 9. Concurrency & correctness

Same guarantees as `/edit/`. Per-row CAS; optimistic-lock failure
surfaces as 409 with an inline "Resolve" link to `/edit/` where the
full side-by-side UX handles the merge. `reported_by` is always
server-set. Ghost list is per-client only.

## 10. Non-goals

- No HTMX.
- No progressive enhancement of the row forms (the `<noscript>` banner
  points at `/edit/`).
- No bulk POST endpoint.
- No status dropdown; completion only.
- No service-layer extraction this round (§6).
- No left-nav rewiring; the dashboard CTA is the entry point.

## 11. Open questions

None.
