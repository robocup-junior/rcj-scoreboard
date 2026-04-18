# League + Stage CRUD Views — Design Spec

**Issue:** [#11 — League + Stage CRUD views (ordered, stage_type selector)](https://github.com/robocup-junior/rcj-scoreboard/issues/11)
**Parent spec:** [`2026-04-15-rcj-scoreboard-design.md`](2026-04-15-rcj-scoreboard-design.md) §6 lifecycle steps 5–6
**Prior spec (tournament frame, host-auth mixins, base templates):**
[`2026-04-17-tournament-crud-views-design.md`](2026-04-17-tournament-crud-views-design.md)
**Status:** approved, ready to plan

---

## 1. Scope

Ship HTML CRUD views for `core.League` and `core.Stage` so a tournament
host can populate the competition structure end-to-end — after
[#10](../../issues/10) creates the tournament shell, this issue lets the
host fill it with leagues (e.g. "Infrared", "Vision") and stages within
each league (e.g. "Round-Robin 1", "Finals"), both ordered and
reorderable.

**In scope**

- `core/league_views.py` — new file containing league + stage class-based
  views (list, create, detail, update, delete, reorder) using the existing
  `HostRequiredMixin` / `PublicOrMemberMixin` from [#9](../../issues/9).
- `core/mixins.py` — one new mixin `_LeagueScopedMixin` (subclass of
  `_TournamentScopedMixin`) that resolves `self.league` from the
  `<abbrev>` URL kwarg. See §3.1.
- `core/tournament_urls.py` — gains ten new routes (see §2).
- `core/forms.py` — four new ModelForms (`LeagueCreateForm`,
  `LeagueUpdateForm`, `StageCreateForm`, `StageUpdateForm`).
- `core/models.py` — `auditlog.register(League)` and
  `auditlog.register(Stage)` appended at module bottom (same pattern as
  `Tournament` in #10; no migration).
- `core/tournament_views.py` — nav wiring: flip `Leagues` `NavItem` to
  enabled, remove `Stages` `NavItem` entirely.
- `templates/league/` and `templates/stage/` — six new templates
  (`league/{list,detail,form,delete}.html`,
  `stage/{form,delete}.html`) reusing the existing
  `_base_tournament.html` frame and the `_form_field.html` partial.
- `templates/base.html` — one new `<script>` tag loading Sortable.js from
  jsDelivr (SRI-pinned).
- `core/tests/test_league_forms.py`, `core/tests/test_stage_forms.py`,
  `core/tests/test_league_views.py`, `core/tests/test_stage_views.py`,
  `core/tests/test_reorder.py`.
- Extension of `core/tests/test_auditlog_registration.py` with one smoke
  test per new model (League, Stage).

**Out of scope (explicit non-goals)**

- `soccer.SoccerStageConfig` form — [#15](../../issues/15). Stages
  created here have `stage_type` set but no `SoccerStageConfig` row;
  the config form lands in #15.
- Team CRUD — [#12](../../issues/12). Delete-protection wording mentions
  "teams" but this spec treats the League→Team relationship only as a
  pre-delete check; creating / editing teams is #12.
- Venue CRUD — [#13](../../issues/13).
- StageEntry management — [#14](../../issues/14).
- Host-visible audit-log UI at `/t/<slug>/audit/` —
  [#40](../../issues/40).
- Registering other models with `django-auditlog` —
  [#38](../../issues/38). That issue's scope effectively loses `Stage`
  (registered here); its remaining targets (Match, StageEntry, Team,
  Referee, ApiToken) are unchanged.
- Keyboard / screen-reader accessibility for reorder. The drag-drop
  interaction is mouse-only in v1; a follow-up ticket can add
  keyboard-driven fallback (arrow-button column or Sortable's
  `handleOnMove` hook). Tracked as a §12 known limitation, not a ticket
  yet.
- Stage `status` transitions. The `status` field (`draft` / `open` /
  `complete`) stays at its `draft` default for all stages created here.
  Transitions belong to the features that earn them: #20 (fixture
  generation) flips to `open`; #27 / #28 (result entry) flip to
  `complete`. Exposed only as a read-only badge on the league detail
  page.
- Any schema change. No new fields, no new constraints, no new
  migrations (except `django-auditlog`'s automatic registrations, which
  also require no migration).

---

## 2. URL layout

All ten new patterns are appended to `core/tournament_urls.py`
(`app_name="tournament"`), so full URL names are
`tournament:league_list`, etc.

| URL | View | Name | Methods |
|---|---|---|---|
| `/t/<slug>/leagues/` | `LeagueListView` | `league_list` | GET |
| `/t/<slug>/leagues/new/` | `LeagueCreateView` | `league_create` | GET, POST |
| `/t/<slug>/leagues/reorder/` | `LeagueReorderView` | `league_reorder` | POST |
| `/t/<slug>/leagues/<abbrev>/` | `LeagueDetailView` | `league_detail` | GET |
| `/t/<slug>/leagues/<abbrev>/edit/` | `LeagueUpdateView` | `league_edit` | GET, POST |
| `/t/<slug>/leagues/<abbrev>/delete/` | `LeagueDeleteView` | `league_delete` | GET, POST |
| `/t/<slug>/leagues/<abbrev>/stages/new/` | `StageCreateView` | `stage_create` | GET, POST |
| `/t/<slug>/leagues/<abbrev>/stages/reorder/` | `StageReorderView` | `stage_reorder` | POST |
| `/t/<slug>/leagues/<abbrev>/stages/<int:pk>/edit/` | `StageUpdateView` | `stage_edit` | GET, POST |
| `/t/<slug>/leagues/<abbrev>/stages/<int:pk>/delete/` | `StageDeleteView` | `stage_delete` | GET, POST |

### 2.1 URL key choices (and why)

- **League URL key is `<abbrev>`.** `League.abbrev` is unique per
  tournament (`core_league_tournament_abbrev_ci_uniq`), human-readable
  (e.g. `IR`, `VIS`, `E1SK`), and semantically stable — the host picks
  it once when naming the league. Abbrev renames go through the edit
  view and break existing URLs, which is acceptable (same cost as
  renaming a tournament slug in #10).
- **Stage URL key is `<int:pk>`.** `Stage.order` is mutable *by design*
  — the whole point of AC #4 is that reorder changes it. Using `order`
  in the URL would mean every drag-drop silently breaks bookmarks and
  browser history. `pk` is opaque but stable across reorders and is the
  only reasonable choice when the resource is explicitly reorderable.

### 2.2 URL resolver gotcha

`<abbrev>` in the URL converter slot is case-sensitive at the HTTP
layer. The database uses a functional unique index on `Upper(abbrev)`
so `ir` and `IR` collide at insert time, but a GET to
`/t/<slug>/leagues/ir/` would 404 while `/t/<slug>/leagues/IR/` resolves.
The view's `get_object` normalises the URL kwarg to uppercase before
querying (`abbrev=abbrev_kwarg.upper()`) so either casing works. This
mirrors `League.save()` which also uppercases on write.

---

## 3. View architecture

### 3.1 Shared plumbing

All views inherit one of the existing mixins from `core.mixins`:

- **Read views** (`LeagueListView`, `LeagueDetailView`) use
  `PublicOrMemberMixin`. Semantics: private tournaments 404 for
  non-members, public + members can read. Consistent with
  `TournamentDashboardView`.
- **Mutating views** (all create / update / delete / reorder) use
  `HostRequiredMixin`. Semantics: visibility check → login redirect →
  host/region-admin/site-admin check. No new scope helper — the
  existing `can_edit_tournament` predicate covers every mutation in
  this spec.

A new mixin `_LeagueScopedMixin` is added to `core/mixins.py`
(subclass of `_TournamentScopedMixin`) to resolve
`self.league` from the `<abbrev>` URL kwarg in the same dispatch phase
as `self.tournament`. Views needing a specific league set
`league_url_kwarg = "abbrev"` and read `self.league` in their
`get_queryset` / `get_context_data`.

### 3.2 Per-view behaviour

**`LeagueListView`** (`PublicOrMemberMixin`, `ListView` subclass)
- Queryset: `self.tournament.leagues.order_by("order", "name")`.
- Context: `{"tournament", "leagues", "can_edit", "nav_items"}`.
- Template: `league/list.html` — drag-drop list if `can_edit`, read-only
  otherwise.

**`LeagueCreateView`** (`HostRequiredMixin`, `CreateView`)
- `form_class = LeagueCreateForm`.
- `form.save()` sets `tournament = self.tournament` and
  `order = league_list.aggregate(Max("order"))["order__max"] or 0) + 1`
  inside a `transaction.atomic()` block that also catches
  `IntegrityError` — same concurrent-insert race pattern as
  `TournamentCreateView` (`core/tournament_views.py:181`), re-rendered
  as a field error.
- Success URL: `league_detail` for the new league.

**`LeagueDetailView`** (`_LeagueScopedMixin`, `PublicOrMemberMixin`,
`TemplateView`)
- Context: `{"tournament", "league", "stages", "can_edit",
  "nav_items"}`. `stages` is `self.league.stages.order_by("order")`.
- Template: `league/detail.html`.

**`LeagueUpdateView`** (`_LeagueScopedMixin`, `HostRequiredMixin`,
`UpdateView`)
- `form_class = LeagueUpdateForm`. Concurrent-abbrev-rename race
  handled the same way as #10's tournament-slug rename: catch
  `IntegrityError` in `form_valid`, convert to field error.
- Success URL: `league_detail`.

**`LeagueDeleteView`** (`_LeagueScopedMixin`, `HostRequiredMixin`,
`DeleteView`)
- `http_method_names = ["get", "post", "head", "options"]` — strips
  `delete` to match the `TournamentDeleteView` rationale (typed
  confirmation cannot be bypassed by a direct HTTP DELETE). See
  `core/tournament_views.py:266` for the original rationale.
- GET renders `league/delete.html` with a typed-abbrev confirmation
  field.
- POST order of checks:
  1. `confirm_abbrev == self.object.abbrev` — mismatch re-renders.
  2. `not self.object.teams.exists()` — else re-render with "League has
     N teams; remove them first" error. This is the AC #5 pre-check; it
     catches leagues with teams that are not (yet) in any StageEntry,
     which the DB-level PROTECT (`StageEntry.team`) does NOT block.
  3. `super().form_valid(form)` wrapped in
     `try/except ProtectedError`. The `except` branch covers (a) the
     race window between the `teams.exists()` pre-check and the actual
     delete, and (b) any future PROTECT-referencing model added after
     this spec (e.g. if #20 makes `Match.stage` PROTECT, a downstream
     cascade through Stage→Match will raise here).
- Success URL: `league_list`.

**`StageCreateView`** (`_LeagueScopedMixin`, `HostRequiredMixin`,
`CreateView`)
- `form_class = StageCreateForm`. `form.save()` sets
  `league = self.league`, `league_app = "soccer"`,
  `order = max(existing) + 1`.
- Success URL: `league_detail`.

**`StageUpdateView`** (`HostRequiredMixin`, `UpdateView`)
- Resolves both league (from `<abbrev>`) and stage (from `<int:pk>`).
  Guards: stage.league_id must match the URL `<abbrev>` — if not, 404
  (prevents URL tampering and keeps error semantics consistent).
- `form_class = StageUpdateForm`. No `league_app`, no `order` —
  `order` changes go through reorder, `league_app` is v1-hardcoded.
- Success URL: `league_detail`.

**`StageDeleteView`** (`HostRequiredMixin`, `DeleteView`)
- Single-button confirmation. No typed confirmation. No `http_method_names`
  restriction — there's nothing to bypass.
- Cascade: stage-delete cascades to `StageEntry` (`CASCADE`) and to
  `SoccerStageConfig` (`CASCADE` per `soccer/models.py:59`). Neither is
  PROTECTed against a stage delete in v1. Still wrap in
  `try/except ProtectedError` to future-proof (same argument as
  League).
- Success URL: `league_detail`.

**`LeagueReorderView`** (`HostRequiredMixin`, `View`, POST-only)
- Accepts JSON body: `{"ordered_ids": [pk1, pk2, ...]}`.
- Validates:
  - Request body is valid JSON with `ordered_ids` list of ints.
  - The submitted IDs, as a set, equal the set of PKs of this
    tournament's leagues. Missing or extra IDs → 400 with a JSON error
    describing the mismatch.
- Reindex: see §5 (Reorder algorithm).
- Response: 204 No Content on success, 400 with
  `{"error": "...", "detail": {...}}` on validation failure.

**`StageReorderView`** (`_LeagueScopedMixin`, `HostRequiredMixin`,
`View`, POST-only)
- Same shape as `LeagueReorderView` but scoped to `self.league.stages`.
- Same 204 / 400 response contract.

---

## 4. Forms

All forms live in `core/forms.py`, next to the existing
`TournamentCreateForm` / `TournamentUpdateForm`.

### 4.1 `LeagueCreateForm` and `LeagueUpdateForm`

```python
class LeagueCreateForm(forms.ModelForm):
    class Meta:
        model = League
        fields = ["name", "abbrev"]
```

- `abbrev` retains its model-level `RegexValidator(r"^[A-Z0-9]+$")`
  (see `core/models.py:285`). Lowercase input is coerced uppercase in
  `League.save()`, so the form accepts either casing at the input
  layer — the model does the coercion. The form's validator runs
  *before* `save()`, which would reject lowercase; overridden via a
  `clean_abbrev` method that uppercases the value before returning it,
  matching the model's saved form.
- `tournament` and `order` are set in the view, not on the form
  (hidden fields would risk tampering; view-level assignment is
  authoritative).
- Model-level unique constraints
  (`core_league_tournament_abbrev_ci_uniq`,
  `core_league_tournament_name_uniq`) surface as form errors via
  `ModelForm.validate_unique` at the usual time. The narrow
  concurrent-insert race is additionally caught in `form_valid` as
  described in §3.2.

`LeagueUpdateForm` is the same `fields` list; editing abbrev is
allowed (constraints and race-catch are the same).

### 4.2 `StageCreateForm` and `StageUpdateForm`

```python
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SWISS,
    STAGE_TYPE_SINGLE_ELIM,
)

_STAGE_TYPE_CHOICES = [
    (STAGE_TYPE_ROUND_ROBIN, "Round-robin"),
    (STAGE_TYPE_SWISS, "Swiss"),
    (STAGE_TYPE_SINGLE_ELIM, "Single elimination"),
]


class StageCreateForm(forms.ModelForm):
    stage_type = forms.ChoiceField(choices=_STAGE_TYPE_CHOICES)

    class Meta:
        model = Stage
        fields = ["name", "stage_type"]


class StageUpdateForm(StageCreateForm):
    pass  # same fields today; separate class reserves future divergence
```

- `league_app` is not on the form. It's set in the view's `form.save()`
  to the string literal `"soccer"`. A comment at the import site
  documents the v1 assumption and points to #38 for the registry
  pattern that would widen this.
- `order` is not on the form. The view assigns it at save time.
- `status` is not on the form. See §1 out-of-scope rationale.

### 4.3 Dependency-direction note

The import
`from soccer.models import STAGE_TYPE_ROUND_ROBIN, ...` in
`core/forms.py` is the **first `core → soccer` import in the
codebase**. Today the dependency direction is strictly `soccer → core`.
This exception is bounded to this one file and documented there with a
comment explaining the v1 constraint and the registry path (#38) that
would invert the dependency. Acceptance of this inversion was a design
decision — the alternative (duplicating the three constants in
`core/forms.py` with a drift-detection test) was judged YAGNI busywork
for a feature with exactly one league app today.

---

## 5. Reorder algorithm

### 5.1 The constraint

`League` has `UniqueConstraint(fields=["tournament", "order"])`; `Stage`
has `UniqueConstraint(fields=["league", "order"])`. Any naive
"update row A to order=3" fails if some other row already holds
`order=3`.

### 5.2 Two-pass reindex inside `transaction.atomic()`

Given a validated `ordered_ids` list of length N (all belonging to the
same parent):

1. **Pass 1 — sentinel offset.** For each target row, set
   `order = pk + 1_000_000`. This is guaranteed unique (PK is unique)
   and guaranteed not to collide with any existing row (all rows are
   the same set, `PositiveIntegerField`'s practical max in RCJ is < 100
   — the `+ 1_000_000` offset sits comfortably above any existing
   order). Implementation uses `Model.objects.filter(pk=pk).update(
   order=pk + 1_000_000)` in a loop, or a single
   `bulk_update(..., fields=["order"])` prepared client-side.
2. **Pass 2 — final assignment.** For each `(rank, pk)` in
   `enumerate(ordered_ids, start=1)`, set `order = rank`.

Both passes are inside a single `transaction.atomic()` block. A
failure in either pass rolls both back; callers never observe a
half-reordered state.

### 5.3 Why not SQL deferrable constraints

PostgreSQL supports `DEFERRABLE INITIALLY IMMEDIATE` which lets
unique-constraint checks be deferred to transaction commit. That would
let us skip the sentinel pass. We don't use it for two reasons:

- SQLite (used in dev + tests) does not support deferrable unique
  constraints. The two-pass approach works on both backends with zero
  divergence.
- Changing a constraint to `deferrable` requires a migration touching
  both the League and Stage tables. Out of scope — this spec adds no
  migrations.

### 5.4 Endpoint contract

`POST /t/<slug>/leagues/reorder/` (and the stage equivalent):

Request:
```json
{"ordered_ids": [3, 1, 2]}
```

Response on success: `204 No Content`.

Response on validation failure: `400 Bad Request` with JSON body
describing the mismatch. Possible failures:

- Request body is not valid JSON → `{"error": "invalid_json"}`.
- `ordered_ids` missing or not a list of ints →
  `{"error": "malformed_body"}`.
- Submitted set ≠ parent's current set →
  `{"error": "id_set_mismatch", "detail": {"missing": [...],
  "extra": [...]}}`.

CSRF applies — the POST is authenticated and mutating. JS wire-up uses
the standard Django `X-CSRFToken` header read from the `csrftoken`
cookie.

### 5.5 Client-side wiring

Sortable.js loaded via jsDelivr in `base.html` once (not per template).
Each list / detail template includes an inline `<script>` block that:

1. Initialises `new Sortable(listEl, { onEnd: handler })` on the
   reorderable `<ul>` / `<ol>` / `<tbody>` element.
2. The `onEnd` handler reads the DOM order of items (each has
   `data-pk="<int>"`), builds the `ordered_ids` payload, and POSTs it
   to the reorder endpoint with the CSRF header.
3. On 204: optionally show a small toast ("Order saved"); no page
   reload needed. On 4xx: show the error inline and force a full-page
   reload so the DOM re-syncs with the server state.

The inline script is the same shape in both templates (modulo the
endpoint URL); factoring it into a shared `static/js/reorder.js` is a
later refinement.

---

## 6. Delete UX

Two different confirmation models, calibrated to blast radius.

### 6.1 League delete — typed-abbrev confirmation

`templates/league/delete.html` mirrors `templates/tournament/delete.html`
(see #10). A text input asks the host to type the league's abbrev
exactly; POST re-renders on mismatch.

The cascade blast: League → CASCADE → Stage → CASCADE → StageEntry;
League → CASCADE → Team. The Team cascade is PROTECTed *only if* the
Team has a StageEntry. That PROTECT is not sufficient for AC #5 which
reads "Deleting a League with existing teams/matches is PROTECTed with
a clear error" — "existing teams" is broader than "teams referenced by
a StageEntry". The view therefore adds the form-layer pre-check
described in §3.2.

### 6.2 Stage delete — single-button confirmation

`templates/stage/delete.html` is a standard Django `DeleteView`
confirmation: a GET-rendered page with a summary of what will be
deleted and a single "Confirm delete" POST button. No typed field.

The cascade blast: Stage → CASCADE → StageEntry, Stage → CASCADE →
SoccerStageConfig. Neither points inbound at Stage with `PROTECT` in
v1. A host misclick deletes the stage plus any frozen entries — which
is the documented v1 behaviour; archive-first deletion (spec §15.4) is
a broader concern tracked in [#45](../../issues/45) for the tournament
level.

The view still catches `ProtectedError` as future-proofing; today the
except branch is unreachable, but #20 (which adds Match) may introduce
`Match.stage` as PROTECT, in which case the catch activates without
further view changes.

### 6.3 HTTP DELETE method

`LeagueDeleteView` strips `delete` from `http_method_names` for the
same reason `TournamentDeleteView` does: Django's `DeletionMixin.delete`
is wired to `View.dispatch` independently of `post()`, so a host with
a valid CSRF token could bypass the typed confirmation by sending
`DELETE /t/<slug>/leagues/IR/delete/`. Stripping the method keeps the
safeguard intact.

`StageDeleteView` does not need this — it has no typed confirmation to
bypass.

---

## 7. Audit-log registration

`core/models.py` gains, at module bottom (after the existing
`auditlog.register(Tournament)`):

```python
auditlog.register(League)  # noqa: E402
auditlog.register(Stage)   # noqa: E402
```

No migration — `django-auditlog` stores change history in its own
`auditlog_logentry` table which was created by #10's migrations.

Issue [#38](../../issues/38) ("django-auditlog integration") originally
listed `Stage` among its targets. Registering here shrinks its scope
by one model; the PR body for #11 calls that out explicitly so #38's
implementer does not duplicate the work. The remaining #38 models
(Match, StageEntry, Team, Referee, ApiToken) are untouched.

`League` was not previously listed by any other ticket — #11 is its
natural home since every mutating view in this spec produces an
auditable action.

---

## 8. Navigation

`core/tournament_views.py:59` defines `_BASE_NAV_ITEMS`, a tuple of
`NavItem` instances rendered as the left-nav on every
`/t/<slug>/...` page. Two items reference `tracking_issue=11`:

```python
NavItem("Leagues", None, False, tracking_issue=11),
NavItem("Stages",  None, False, tracking_issue=11),
```

On this spec's landing:

- The `Leagues` entry flips to
  `NavItem("Leagues", "tournament:league_list", True)`.
- The `Stages` entry is **deleted entirely**. Rationale: stages are
  nested under leagues (both structurally and in the URL), so a
  top-level "Stages" tab is misleading. Cross-league stage visibility,
  if ever needed, belongs in #26 (schedule) or #30 (public views), not
  in the host frame.

---

## 9. Templates

### 9.1 File layout

```
templates/
  league/
    list.html          # reorderable league list
    detail.html        # league info + reorderable stages list
    form.html          # shared create / edit (uses _form_field.html)
    delete.html        # typed-abbrev confirmation
  stage/
    form.html          # shared create / edit
    delete.html        # single-button confirmation
```

All six extend `templates/tournament/_base_tournament.html` (the same
frame the dashboard / edit / create / delete tournament templates use).

### 9.2 `league/list.html`

- Table / unordered-list of leagues, each row with a drag handle icon
  (`bi-grip-vertical` from Bootstrap Icons — already loaded), the
  league's abbrev + name, and Edit / Delete buttons (host-only).
- `data-pk="{{ league.pk }}"` on each row.
- "New league" button (host-only) links to `league_create`.
- Sortable.js initialisation in an inline `<script>` block, with the
  `onEnd` handler POSTing to `{% url 'tournament:league_reorder' slug=tournament.slug %}`.
- Host-only chrome (drag handles, Edit / Delete, New league button) is
  gated on `{% if can_edit %}`.

### 9.3 `league/detail.html`

- League metadata card: abbrev, name, created date.
- Edit / Delete buttons for the league (host-only).
- Stages list: same drag-drop pattern as the league list, but scoped
  to `{% url 'tournament:stage_reorder' slug=tournament.slug abbrev=league.abbrev %}`.
- Each stage row shows: drag handle, name, stage_type (human-readable
  label from `_STAGE_TYPE_CHOICES`), status badge (read-only).
- "New stage" button (host-only) links to `stage_create`.

### 9.4 `league/form.html` and `stage/form.html`

Thin wrappers around `{% include "tournament/_form_field.html" %}` — the
partial introduced in #10 handles label, widget, errors, help-text, and
`aria-invalid`. Forms mirror the visual style of
`templates/tournament/edit.html`.

### 9.5 `league/delete.html`

Mirrors `templates/tournament/delete.html`: warning banner listing
cascade targets (N stages, N teams), a text input asking the host to
re-type the league's abbrev, a POST form with CSRF token, and an
error slot for the pre-check "League has teams" case.

### 9.6 `stage/delete.html`

Standard `DeleteView` confirmation. Warning banner listing cascade
targets (N stage entries, soccer config if present), POST form with a
single "Delete stage" button.

### 9.7 Sortable.js loading

`templates/base.html` appends one `<script>` tag after the Bootstrap
bundle:

```html
<script src="https://cdn.jsdelivr.net/npm/sortablejs@1.15.2/Sortable.min.js"
        integrity="sha384-<SRI-HASH-AT-IMPLEMENTATION-TIME>"
        crossorigin="anonymous"
        defer></script>
```

The exact minor version and SRI hash are pinned at implementation time
(the plan captures the concrete version). A CSP `script-src` update is
not needed — the project has no CSP header today; introducing one is
tracked elsewhere.

---

## 10. Testing

All new tests use the existing `pytest-django` + `factory_boy` setup
and live under `core/tests/`.

### 10.1 Form tests

- `test_league_forms.py`
  - `clean_abbrev` uppercases lowercase input.
  - Regex validator rejects `"IR-1"`, `"ir foo"`, `""`.
  - Name + abbrev uniqueness per tournament surfaces as form errors.
- `test_stage_forms.py`
  - `stage_type` choices are exactly the three soccer values, in the
    documented order.
  - Form rejects unknown `stage_type` values.
  - Form does not expose `league_app`, `order`, or `status` fields
    (asserts on `form.fields.keys()`).

### 10.2 View tests

`test_league_views.py` and `test_stage_views.py` cover, for each of
create / detail / update / delete:

- Anonymous visitor on private tournament: 404 (leak-free).
- Anonymous on public tournament: 200 for read views; redirect-to-login
  for mutating views.
- Authenticated non-member on private: 404.
- Editor (not host): 403 on mutating views.
- Host: 200 / 302 on all views.
- Region admin of the tournament's region: 200 / 302 (site-admin
  passes via `is_superuser`, covered once).

Specific delete-path cases:

- `LeagueDeleteView`: typed-abbrev mismatch re-renders with error,
  does not delete.
- `LeagueDeleteView`: league with teams (no StageEntries) → pre-check
  re-renders with error, does not delete.
- `LeagueDeleteView`: league with teams that have StageEntries → the
  pre-check catches it (teams.exists() is true), same path as above.
  A second targeted test mocks the race window by bypassing the
  pre-check and asserting the `ProtectedError` catch produces a
  messages-framework error rather than a 500.
- `StageDeleteView`: happy path deletes; StageEntry rows cascade away;
  SoccerStageConfig row cascades away (test uses the existing
  `SoccerStageConfigFactory` in `soccer/tests/factories.py` — #15
  adds the *form* but the model + factory already exist, so the
  cascade is testable today).

### 10.3 Reorder tests (`test_reorder.py`)

Cover both `LeagueReorderView` and `StageReorderView`:

- **Happy path — full reverse**: POST
  `{"ordered_ids": [pk3, pk2, pk1]}`; assert the rows now have
  `order=1,2,3` matching the submitted sequence.
- **Single-swap**: POST with two adjacent items swapped; assert
  only those two rows changed.
- **No-op**: POST with the current order; assert idempotent.
- **Malformed body**: POST non-JSON, missing `ordered_ids`, non-int
  list elements — each returns 400 with the documented error shape.
- **ID set mismatch — missing**: POST `[pk1, pk2]` for a parent with
  three children; returns 400 with `detail.missing=[pk3]`.
- **ID set mismatch — extra**: POST including a pk from a *different*
  parent (e.g. another league's stage); returns 400 with
  `detail.extra=[...]`.
- **Atomicity**: monkeypatch the pass-2 loop to raise mid-transaction;
  assert every row's `order` is restored to its pre-POST value.
- **Auth**: anonymous → login redirect; editor → 403; host → 204.

### 10.4 Audit-log tests

`test_auditlog_registration.py` (existing file from #10) gains two
analogous tests:

- Creating a League produces a LogEntry with `action=create`.
- Updating a Stage's name produces a LogEntry with `action=update` and
  `name` in `changes_dict`.

---

## 11. Acceptance criteria mapping

| AC | Covered by |
|---|---|
| #1 — Host can add/edit/reorder/delete Leagues within a tournament. | §3.2 League views; §5 reorder; §10.2 view tests; §10.3 reorder tests. |
| #2 — Host can add/edit/reorder/delete Stages within a League. | §3.2 Stage views; §5 reorder; §10.2 view tests; §10.3 reorder tests. |
| #3 — Stage form exposes `stage_type` as a choices dropdown limited to soccer's three types for now (sourced from `league_app=soccer`). | §4.2 form definition; §10.1 form tests. |
| #4 — Changing stage order reindexes `order` safely. | §5 two-pass reindex inside `transaction.atomic()`; §10.3 atomicity test. |
| #5 — Deleting a League with existing teams/matches is PROTECTed with a clear error. | §3.2 pre-check + ProtectedError catch; §6.1; §10.2 delete-path tests. |

---

## 12. Known limitations (deliberate v1 cuts)

- **No keyboard / screen-reader accessibility for reorder.** Sortable.js
  is mouse-and-touch only; no `Tab`/`Space`/arrow-key support.
  Hosts using assistive tech cannot reorder. Django admin is the
  available escape hatch; a dedicated follow-up ticket should add
  keyboard support (e.g. arrow-button fallback column) before v1.0 of
  the deployed scoreboard.
- **No "Stages" flat view.** Stages are per-league only. Cross-league
  visibility (e.g. "all round-robins happening on Saturday") belongs
  with the schedule view (#26) or public schedule page (#30).
- **`status` is read-only in v1.** No way to un-complete a stage, no
  way to manually advance `draft → open`. Both transitions are
  side-effects of later features (#20, #27, #28). Django admin
  remains the escape hatch for stuck state.
- **Stage orphan state.** A Stage created here has `stage_type` set
  but no `SoccerStageConfig` row. Fixture generation (#20) fails on
  such stages. #15 adds the config form; this spec does not front-run
  it. The league detail page has no "Configure" button pointing to a
  #15 URL; following the #10 nav-item pattern, such a button can be
  added (as a disabled placeholder) when #15 is next on the slate.

---

## 13. Dependencies and follow-ups

**Depends on (already shipped):**
- #9 — `HostRequiredMixin`, `PublicOrMemberMixin`,
  `_TournamentScopedMixin`.
- #10 — base templates (`base.html`, `_base_tournament.html`,
  `_form_field.html`), `tournament_urls.py`, `auditlog` wiring,
  `HomeView`.

**Unblocks:**
- #12 — Team CRUD. Teams are scoped to a league, so #12 will nest its
  URLs under `/t/<slug>/leagues/<abbrev>/teams/`.
- #14 — StageEntry management. Entries are scoped to a stage; the URL
  pattern will be `/t/<slug>/leagues/<abbrev>/stages/<int:pk>/entries/`.
- #15 — SoccerStageConfig form. Nested under a stage, e.g.
  `/t/<slug>/leagues/<abbrev>/stages/<int:pk>/config/`.

**Scope reduction in other tickets:**
- #38 loses `Stage` from its registration list (registered here).
