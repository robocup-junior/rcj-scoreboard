# Match result entry form — design

**Issue:** [#27 Match result entry form (HTML, optimistic lock, 409 side-by-side UX, mobile)](https://github.com/mrshu/rcj-scoreboard/issues/27)
**Milestone:** Phase 1 MVP
**Depends on:** #16 (auth/scopes), #9 (Match model & state machine)
**Spec anchors:** §5.2 state machine, §9.7 editor/host collaboration, §10.5 concurrency model, §12.2a reopen companion (out of scope, referenced)

## 1. Purpose

Editors (scorekeepers) spend more tournament-day time in this form than anywhere else — it is the primary write surface in the app. The form submits the result of a single match with strong correctness guarantees under concurrent edits.

Three properties are load-bearing:

1. **Optimistic-lock correctness.** Two editors editing the same match must never silently clobber each other.
2. **No lost input.** When a 409 conflict fires, the losing editor's typed values must remain visible and recoverable.
3. **Mobile usability.** The score table is tablet-first; tap targets on goals inputs must be touch-friendly.

## 2. Scope

**In scope:**

- HTML form at `/t/<slug>/matches/<code>/edit/`.
- GET/POST view with optimistic-lock compare-and-swap via `Match.objects.filter(pk, version=v).update(...)`.
- 409 re-render template with side-by-side current-vs-yours values and three resolution choices.
- Status-aware field rendering (goals hidden on cancel; forfeit side radio on forfeit).
- Auto-computed points (via existing `Match._apply_auto_fills`).
- Tests covering happy path, stale submit, illegal transitions, forfeit, optimistic-lock race.
- Stopgap dashboard entry point until #28 ships the results-entry grid.

**Out of scope (see issue "Depends on" / "Out of scope"):**

- API `PATCH` endpoint (#35).
- Results-entry grid (#28).
- Reopen endpoint (#29) — terminal statuses render read-only with a pointer to host-side reopen.
- Any public schedule/standings view (#30).

## 3. User flow

### 3.1 Landing on the page

Editors arrive via a stopgap panel on the tournament dashboard (`templates/tournament/dashboard.html`):

- A compact form titled "Enter a result" with a `<input name="code">` and a "Go" button. Submission redirects to `/t/<slug>/matches/<code>/edit/`. Unknown codes render a flash and return to the dashboard.
- Below it, a list (max 10) of the tournament's `status=scheduled` matches ordered by `scheduled_start asc`, each linking to its edit URL.

Both elements render only when `can_enter_results(user, tournament)` is true. This discovery surface is an explicit stopgap; when #28 lands, #28's grid replaces it and this panel can be removed.

### 3.2 GET `/t/<slug>/matches/<code>/edit/`

- Scope chain: `PublicOrMemberMixin` visibility → authenticated → `can_enter_results`.
- Terminal statuses (`cancelled`, `withdrawn_forfeit`) render `match_edit_terminal.html`: a read-only summary with a banner saying "This match is in a terminal state. A host can reopen it." No form.
- Otherwise the page renders `match_edit.html`:
  - **Match context header**: stage + round + scheduled_start + venue + referees; match `code` in a `.lg-code` pill; team names + country flags.
  - **Score panels**: two `.panel` cards in a `row row-cols-1 row-cols-md-2 g-3`. Each card has the team name, flag, and a typeable stepper for goals.
  - **Status selector**: `<select>` with labels from `Match.Status.labels`, choices from `_ALLOWED_NEXT_STATUS[current_status] − {withdrawn_forfeit}`.
  - **Forfeit side radio**: shown when current or selected status is `forfeited`. Two radios: "Home forfeits (home 0 : away wins)" and "Away forfeits (home wins : away 0)". Explicit labels prevent inversion bugs.
  - **Comment**: `<textarea>` (max 2000 chars, whitespace-trimmed).
  - **Hidden**: `version` (the row's current version).
  - **Submit**: primary button "Save result".

### 3.3 POST — happy path

1. `MatchResultForm(request.POST, instance=match)` validates. Errors → re-render with field errors.
2. `submitted_version = form.cleaned_data["version"]`.
3. Build update payload from `form.cleaned_data`:
    - `status`: from form.
    - `home_goals`, `away_goals`: from form (or `None` when status is `scheduled` / `cancelled`).
    - `home_points`, `away_points`: `None` for completed (model auto-fills via `_apply_auto_fills` on next load); computed from `forfeit_side` + `tournament.points_win` for forfeited; `None` for scheduled/cancelled.
    - `comment`: from form.
    - `reported_by`, `reported_at`: `request.user` and `timezone.now()` iff status ≠ `scheduled`. Set to `None` when status is `scheduled`.
    - `version = F("version") + 1`.
4. **State-machine re-check**: mutate an in-memory copy of `match` with the payload and call `Match._validation_errors()`. Any error → re-render form with errors. This mirrors `.save()` behaviour since the CAS bypasses `.save()`.
5. **CAS** inside `transaction.atomic()`:
   ```python
   updated = Match.objects.filter(pk=match.pk, version=submitted_version).update(**payload)
   ```
6. `updated == 1` → call `soccer.fixtures.resolve_downstream_placeholders(refreshed_match)` in the same transaction. Flash "Result saved." Redirect to tournament dashboard (v1; match-detail page is #30).
7. `updated == 0` → 409 path (§3.4).

### 3.4 POST — 409 conflict path

1. Refresh: `current = Match.objects.get(pk=match.pk)` (or 404 if the row was deleted — unusual but handled).
2. Build `user_submission` dict from `form.cleaned_data` (status, home_goals, away_goals, forfeit_side, comment).
3. Rebuild form bound to the refreshed instance, then override initial data with `user_submission` — so the typed-in values survive into the form inputs. The hidden `version` field now carries `current.version`.
4. Query `auditlog` for the most recent `LogEntry` on this `Match` row to populate the conflict banner: `other_editor` (email) and `other_timestamp` (rendered via `naturaltime`). If no auditlog entry (edge case: first save happened via raw SQL), fall back to `current.reported_by` / `current.updated_at`.
5. Render `match_edit_conflict.html` with context:
   - `form` — pre-filled with `user_submission`, hidden version = `current.version`.
   - `current_values` — a read-only dict of the refreshed row's values for the "Alice's values" column.
   - `other_editor`, `other_timestamp` — for the banner.
   - `has_scores_conflict` — whether the refreshed row's goals differ from the user's submission (affects which cells highlight in the side-by-side grid).

### 3.5 Resolution choices on the 409 page

The 409 form has a `<select name="resolution">` driven by three submit buttons, each with a different `value`:

| button | POST value | server action |
|---|---|---|
| Keep mine | `resolution=keep_mine` | Run the CAS again using the user's submitted values + the new `current.version`. Can race again (→ 409 again); that is correct. |
| Use theirs | `resolution=use_theirs` | No write. Redirect to dashboard with "Kept the existing result." flash. |
| *(main submit below the form)* | `resolution=manual` (default) | Normal POST path (§3.3) with whatever the user edited in the inputs, against the new version. |

When `resolution=keep_mine`, the view reconstructs the payload from the user's previously-submitted values (carried through hidden form fields named `user_<field>` populated on the 409 template) rather than re-reading `request.POST`'s normal inputs. This preserves the user's intent even if the stepper widget's `+`/`−` buttons would trigger without them meaning to change anything.

## 4. Models — no changes

`Match.version`, `Match._ALLOWED_NEXT_STATUS`, `Match._apply_auto_fills`, and `Match._validation_errors()` are already implemented (issue #9 / recent #26 work). This issue adds no migrations.

## 5. File layout

### New files

- `soccer/forms.py` — `MatchResultForm`.
- `soccer/views.py` — `MatchEditView`.
- `soccer/urls.py` — populated; route `matches/<str:code>/edit/` name `match_edit`.
- `templates/soccer/match_edit.html` — normal form template.
- `templates/soccer/match_edit_conflict.html` — 409 template (extends `match_edit.html`).
- `templates/soccer/match_edit_terminal.html` — read-only terminal-status view.
- `static/js/match_stepper.js` — tiny vanilla JS enhancer for `[−]` / `[+]` buttons (sibling number input inc/dec with min=0).
- `soccer/tests/test_match_edit_view.py` — all view-level tests (see §8).

### Modified files

- `rcj_scoreboard/urls.py` — add `path("t/<slug:slug>/", include("soccer.urls"))` as a sibling to the existing `core.tournament_urls` mount. Both share the same prefix; Django resolves the union of their patterns.
- `core/tournament_views.py` — `TournamentDashboardView.get_context_data` adds `recent_scheduled_matches` (when `can_enter_results`) and handles the POST "jump to code" lookup.
- `templates/tournament/dashboard.html` — add the stopgap panel, editor-visibility-gated.
- `templates/base.html` — add `<script src="{% static 'js/match_stepper.js' %}" defer></script>` (or lazy-load only on the edit page via a `{% block extra_js %}` hook — whichever matches existing conventions; lean toward the latter).

## 6. `MatchResultForm`

```python
class MatchResultForm(forms.ModelForm):
    forfeit_side = forms.ChoiceField(
        choices=[("home", "Home forfeits (home 0 : away wins)"),
                 ("away", "Away forfeits (home wins : away 0)")],
        required=False,
        widget=forms.RadioSelect,
    )
    version = forms.IntegerField(widget=forms.HiddenInput, min_value=0)

    class Meta:
        model = Match
        fields = ["home_goals", "away_goals", "status", "comment"]
        widgets = {
            "home_goals": _NumericStepperWidget(),
            "away_goals": _NumericStepperWidget(),
            "comment": forms.Textarea(attrs={"rows": 3, "maxlength": 2000}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        instance: Match = self.instance
        allowed = Match._ALLOWED_NEXT_STATUS[instance.status] - {Match.Status.WITHDRAWN_FORFEIT}
        self.fields["status"].choices = [(s.value, s.label) for s in allowed]
        self.fields["home_goals"].required = False
        self.fields["away_goals"].required = False
        self.fields["version"].initial = instance.version

    def clean(self):
        cleaned = super().clean()
        status = cleaned.get("status")
        hg, ag = cleaned.get("home_goals"), cleaned.get("away_goals")

        if status in (Match.Status.COMPLETED, Match.Status.FORFEITED):
            if hg is None:
                self.add_error("home_goals", "Required for this status.")
            if ag is None:
                self.add_error("away_goals", "Required for this status.")
        if status == Match.Status.FORFEITED and not cleaned.get("forfeit_side"):
            self.add_error("forfeit_side", "Choose which team forfeited.")
        if status in (Match.Status.SCHEDULED, Match.Status.CANCELLED):
            cleaned["home_goals"] = None
            cleaned["away_goals"] = None
        return cleaned
```

- `_NumericStepperWidget` is a subclass of `NumberInput` that sets `inputmode="numeric"`, `min="0"`, and a CSS class so the template can render the adjacent `[−]` / `[+]` buttons.
- The view computes points from `forfeit_side` before the CAS.

## 7. Templates

### 7.1 `match_edit.html`

Extends `base.html`. Uses the new Linear Light primitives:

- `{% block main_head %}` — match code pill + stage/league name + breadcrumb.
- `{% block content %}`:
  - `.meta-row` with scheduled_start, venue, referees.
  - `<form method="post">{% csrf_token %}` containing:
    - Two `.panel` score cards in `row row-cols-1 row-cols-md-2 g-3`.
    - Status select (full-width on mobile).
    - Forfeit side radios (shown via a small `hx-boost`-free JS toggle keyed off the status select — hidden otherwise).
    - Comment textarea.
    - Hidden `version` field.
    - Submit button row.

### 7.2 `match_edit_conflict.html`

Extends `match_edit.html` and overrides the content block to:

1. Prepend an `.alert.alert-warning` banner: "⚠ This match was updated by **{{ other_editor }}** {{ other_timestamp|naturaltime }}. Your entry conflicts."
2. Render a side-by-side table above the form: two columns ("Current (from {{ other_editor }})" and "Your entry"). Cells with conflicts highlighted in orange.
3. Above the main form submit, two accelerator buttons:
   - `<button type="submit" name="resolution" value="keep_mine" class="btn btn-warning">Keep mine</button>`
   - `<button type="submit" name="resolution" value="use_theirs" class="btn btn-secondary">Use theirs</button>`
4. Below those, the editable form (pre-filled with user's previous values) with its own submit ("Save merged values" → `resolution=manual`).
5. Hidden fields `user_home_goals`, `user_away_goals`, `user_status`, `user_forfeit_side`, `user_comment` carry the user's original submission verbatim — the view reads these when `resolution=keep_mine`.

### 7.3 `match_edit_terminal.html`

Read-only summary + an info alert: "This match is {{ status }}. To re-enter a result, a host must reopen it." (Host-reopen is #29.)

## 8. Tests

File: `soccer/tests/test_match_edit_view.py`. All tests use the existing `factories.py`.

### 8.1 GET
1. `test_get_renders_form_for_editor` — status select has only allowed transitions; hidden version matches instance; stepper buttons present.
2. `test_get_terminal_status_renders_readonly` — cancelled match → terminal template, no form.
3. `test_non_editor_forbidden` — anon (public tournament) → login redirect; anon (private) → 404; member-but-not-editor → 403; non-member (private) → 404.

### 8.2 Happy path
4. `test_happy_submit_completed` — valid POST → 302 + state = completed + points auto-filled + `reported_by`/`reported_at` set + version bumped.
5. `test_forfeit_home_flow` — `status=forfeited, forfeit_side=home` → points `(0, points_win)`; labels verified.
6. `test_forfeit_requires_side` — missing `forfeit_side` → field error.
7. `test_cancel_clears_result_fields` — scheduled → cancelled → all result fields null.
8. `test_placeholder_resolution_runs_on_completion` — downstream match with `home_placeholder` referencing this code gets its `home_team` populated and version bumped after this match completes.

### 8.3 Validation / state-machine
9. `test_illegal_transition_renders_form_error` — completed → scheduled (blocked) → 200 with error on `status`, no DB change.
10. `test_completed_requires_goals` — status=completed without goals → form errors on both fields.

### 8.4 Conflict (409) path
11. `test_stale_submit_renders_409_with_both_values` — A commits v0→v1; B's POST with v0 → 200, conflict template, banner cites A, current column = A's values, form pre-filled with B's values, hidden version = 1.
12. `test_409_keep_mine_retries_successfully` — resolution=keep_mine with new version → B's values persisted, version=2.
13. `test_409_use_theirs_writes_nothing` — resolution=use_theirs → no DB write, version unchanged.
14. `test_409_let_me_decide_normal_submit` — user edits one pre-filled value and resubmits (resolution=manual, new version) → merged values persisted.
15. `test_optimistic_lock_race_simulation` — two sequential CAS calls with the same `submitted_version` — exactly one succeeds, the other returns `updated == 0` and would render the 409 template.

### 8.5 Dashboard stopgap (`core/tests/test_tournament_dashboard.py` — augment)
16. `test_dashboard_shows_recent_scheduled_matches_for_editor` — editor sees the panel and N most-recent scheduled matches.
17. `test_dashboard_jump_to_code_redirects` — POST a known code → 302 to edit URL; unknown code → flash + stay on dashboard.

## 9. Concurrency & correctness notes

- The CAS runs inside `transaction.atomic()`. The refresh-on-409 happens *outside* that transaction (it's just a read of the now-committed other write).
- `resolve_downstream_placeholders(match)` runs AFTER the atomic() block commits. Resolver failures log + flash a warning but do not roll back the feeder result. Previously this ran inside `atomic()` per spec §10.5, but that meant a single corrupted downstream row could brick the feeder score entry by rolling back the entire transaction. The spec was updated (round-1 codex fix) to reflect the new best-effort ordering: atomic feeder commit → best-effort downstream propagation.
- The 409 path does **not** acquire any lock. Two editors who both hit 409 and both click "Keep mine" in the same second will each try a CAS; one wins, the other re-enters 409. Correct by construction.
- `reported_by`/`reported_at` are server-set, not user-editable. They are ignored if present in `request.POST`.

## 10. Non-goals / explicit decisions

- **No HTMX.** The project does not use HTMX; the 409 path is a full-page re-render. Adding HTMX for this form would be a stack-wide change, out of scope.
- **No points override UI.** Points are auto-computed (completed) or derived from `forfeit_side` (forfeited). Hosts with a legitimate need to override can use Django admin in v1.
- **No real-time collaboration signals.** Spec §9.7's "toast on reopen" is #29. This issue only renders the 409 UX; there is no server-push.
- **No withdrawn_forfeit in the dropdown.** That status is only reached via `StageEntry.withdraw()`; the form doesn't expose it.
- **No custom stepper widget library.** A ~20-line vanilla JS file is sufficient.

## 11. Open questions

None. All prior decisions are recorded in §1–§10. If discrepancies emerge during implementation, update this document before drifting.
