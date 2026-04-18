# Team CRUD Views + CSV Import — Design Spec

**Issue:** [#12 — Team CRUD views + CSV import (host)](https://github.com/robocup-junior/rcj-scoreboard/issues/12)
**Parent spec:** [`2026-04-15-rcj-scoreboard-design.md`](2026-04-15-rcj-scoreboard-design.md) §5.1
**Prior specs:**
- [`2026-04-17-team-venue-stageentry-design.md`](2026-04-17-team-venue-stageentry-design.md) — `Team` model (#7)
- [`2026-04-18-league-stage-crud-views-design.md`](2026-04-18-league-stage-crud-views-design.md) — league/stage CRUD patterns reused here (#11)

**Status:** approved, ready to plan

---

## 1. Scope

Ship HTML CRUD views for `core.Team` plus a host-only CSV import flow, so
a tournament host can populate a league's roster either row-by-row or in
bulk. Builds on the model (#7) and the league scaffolding (#11).

**In scope**

- `core/team_views.py` — new file with `TeamListView`, `TeamCreateView`,
  `TeamUpdateView`, `TeamDeleteView`, `TeamImportUploadView`,
  `TeamImportConfirmView`.
- `core/forms.py` — `TeamForm` (create/edit) and `TeamImportUploadForm`
  (file upload + size validation).
- `core/csv_import.py` — new module with a pure
  `parse_teams_csv(file_like, league) → ParsedImport` function. No DB
  writes, no session access, no request dependency.
- `core/tournament_urls.py` — six new routes under
  `/t/<slug>/leagues/<abbrev>/teams/`.
- `core/mixins.py` — no new mixin; reuse `_LeagueScopedMixin` (#11).
- `core/models.py` — `auditlog.register(Team)` appended at module
  bottom. No migration.
- `core/tournament_views.py` — remove the disabled top-level `Teams`
  nav entry (mirrors #11's removal of `Stages`); add a "Teams" link to
  the league detail page's card actions.
- `templates/team/` — five new templates: `list.html`, `form.html`,
  `delete.html`, `import_upload.html`, `import_preview.html`.
- Tests — `test_team_forms.py`, `test_team_views.py`,
  `test_csv_import.py`, `test_team_import_views.py`, plus one smoke
  test in `test_auditlog_registration.py`.

**Out of scope (explicit non-goals)**

- **Public / anonymous team rendering.** The `Team` model carries a
  documented public/member-only field split (parent spec §5.1); public
  rendering lands with #30. This spec covers the host-UI + member read
  path only.
- **Member-only DRF serializer split.** #31 covers API serializers.
- **`StageEntry` management.** #14. The delete-protection path via
  `StageEntry` is exercised by this spec but creating/editing entries
  is #14's concern.
- **`Match` PROTECT reference.** #16. Until #16 ships, only
  `StageEntry` blocks team delete; the `ProtectedError` catch in the
  delete view activates automatically when #16 lands.
- **Inline row editing in the preview.** On CSV errors, the host
  edits the file locally and re-uploads. A future issue can add
  in-place row editing if hosts push back.
- **CSV export.** Downloading the current roster as a CSV (for
  round-trip edits) is covered by `/t/<slug>/export/` (parent spec
  §15), not this issue.
- **Dry-run API endpoint.** Import is host-UI only. Avoids a second
  permission model and keeps #31's DRF work independent.
- **Editor role for team CRUD.** Per parent-spec-deviation §9.2,
  editors remain scorekeeper-only in Phase 1. All mutations
  (create, edit, delete, import) use `HostRequiredMixin`.
- **Any schema change.** No new fields, no new constraints, no new
  migrations. `Team` ships as-is from #7.

---

## 2. URL layout

All six patterns appended to `core/tournament_urls.py`
(`app_name="tournament"`), so full URL names are `tournament:team_list`,
etc.

| URL | View | Name | Methods |
|---|---|---|---|
| `/t/<slug>/leagues/<abbrev>/teams/` | `TeamListView` | `team_list` | GET |
| `/t/<slug>/leagues/<abbrev>/teams/new/` | `TeamCreateView` | `team_create` | GET, POST |
| `/t/<slug>/leagues/<abbrev>/teams/import/` | `TeamImportUploadView` | `team_import` | GET, POST |
| `/t/<slug>/leagues/<abbrev>/teams/import/confirm/` | `TeamImportConfirmView` | `team_import_confirm` | POST |
| `/t/<slug>/leagues/<abbrev>/teams/<int:pk>/edit/` | `TeamUpdateView` | `team_edit` | GET, POST |
| `/t/<slug>/leagues/<abbrev>/teams/<int:pk>/delete/` | `TeamDeleteView` | `team_delete` | GET, POST |

### 2.1 URL key choices

- **Team URL key is `<int:pk>`**, not `<name>`. Same reasoning as Stage
  in #11: `name` is mutable via the edit view and via CSV upsert (see
  §5/§6). Using it in URLs would mean every successful update silently
  breaks bookmarks and browser history. `pk` is opaque but stable.
- **No `team_detail` route.** In Phase 1, the edit view doubles as the
  de-facto detail page. A read-only detail view would add a template +
  test surface for no unique content beyond what the edit form shows.
  Public team detail rendering lands with #30.
- **No `team_reorder` route.** `Team.Meta.ordering = ["league", "name",
  "id"]` — roster order is alphabetical by default. There is no
  per-league `order` field on `Team` (unlike League/Stage). Seeding
  happens via `StageEntry.seed` (#14), not via Team.
- **Import confirm is POST-only.** The preview page is rendered by the
  upload view's POST branch (see §6); the confirm view has no GET
  rendering to expose.

### 2.2 Nav wiring

`core/tournament_views.py`'s `_BASE_NAV_ITEMS` currently contains a
top-level `Teams` entry flagged disabled with `tracking_issue=12`. This
spec **removes** that entry entirely, mirroring the way #11 removed the
top-level `Stages` entry: teams are nested under leagues (both
structurally and in the URL), so a top-level "Teams" tab is misleading.
A hypothetical cross-league flat team list belongs in a later ticket
(e.g. the public views in #30), not in the host frame.

The league detail page (#11) gains a "Teams" link in its card actions,
pointing at `tournament:team_list` for the current league. That is the
only navigation path to the team views.

---

## 3. View architecture

### 3.1 Shared plumbing

All six views compose `_LeagueScopedMixin` (from #11) to resolve
`self.get_league()` from the `<abbrev>` URL kwarg.

- **Read view** (`TeamListView`) uses `PublicOrMemberMixin`. Host-only
  chrome (New / Import / Edit / Delete buttons) is template-gated on
  `can_edit`. Rationale: editors are day-of scorekeepers and need to
  look up team info while entering scores; gating the whole list view
  on `HostRequiredMixin` would block them unnecessarily.
- **Mutating views** (create / update / delete / import upload / import
  confirm) use `HostRequiredMixin`. Per parent-spec-deviation §9.2,
  editors are not permitted to CRUD teams in Phase 1.

### 3.2 Member-field visibility helper

`TeamListView.get_context_data` computes:

```python
ctx["can_see_member_fields"] = (
    request.user.is_authenticated
    and can_enter_results(request.user, self.tournament)
)
```

`can_enter_results` (existing, `core/scopes.py:108`) returns True for
site admins, region admins, hosts, and editors — i.e. anyone with
tournament membership. Anonymous on public tournaments see the
public-only columns (name, country, start_number, seed) and hide
mentor/members. This keeps the `Team` public/member split (parent
spec §5.1) at the field level, orthogonal to who can *visit* the page.

### 3.3 Per-view behaviour

**`TeamListView`** (`PublicOrMemberMixin`, `_LeagueScopedMixin`,
`ListView`)

- Queryset: `self.get_league().teams.all()` — `Team.Meta.ordering`
  (`["league", "name", "id"]`) gives alphabetical-by-name.
- Context: `{tournament, league, teams, can_edit,
  can_see_member_fields, nav_items}`.
- Template: `team/list.html`.

**`TeamCreateView`** (`HostRequiredMixin`, `_LeagueScopedMixin`,
`CreateView`)

- `form_class = TeamForm`. `form_valid` sets `form.instance.league =
  self.get_league()`.
- Wraps the `super().form_valid()` call in `transaction.atomic()` with
  an `IntegrityError` catch — a race between `ModelForm.validate_unique`
  and the DB insert on `(league, name)` or `(league, start_number)`
  surfaces as a field error on the form, not a 500. Mirrors
  `LeagueCreateView`'s pattern (`core/league_views.py`).
- Success URL: `team_list`.

**`TeamUpdateView`** (`HostRequiredMixin`, `_LeagueScopedMixin`,
`UpdateView`)

- `pk_url_kwarg = "pk"`. `get_queryset() = self.get_league().teams.all()`
  — URL tampering with a `pk` from a different league 404s instead of
  editing the wrong team.
- Same `transaction.atomic()` + `IntegrityError` catch as Create; handles
  concurrent rename or start_number reassignment races.
- Success URL: `team_list`.

**`TeamDeleteView`** (`HostRequiredMixin`, `_LeagueScopedMixin`,
`DeleteView`)

- `pk_url_kwarg = "pk"`. `get_queryset() = self.get_league().teams.all()`
  (same guard as Update).
- Single-button confirmation. No typed-name gate — PROTECT via
  `StageEntry.team` already blocks deletes for any team in play, and
  before a team enters any stage, a misclick-delete is recoverable
  (re-enter via form or re-run CSV).
- `http_method_names = ["get", "post", "head", "options"]` — strips
  HTTP DELETE for consistency with the #11 pattern even though there
  is no typed confirmation to bypass. Keeps the "only POST mutates"
  invariant uniform across the codebase.
- POST wraps `super().post()` in `try/except ProtectedError`. On catch,
  re-renders `team/delete.html` with an error message naming the
  blocker class: *"This team cannot be deleted because it is entered
  in one or more stages. Withdraw its stage entries first, or delete
  the stage."* Mirrors `LeagueDeleteView`'s recovery path.
- Success URL: `team_list`.

**`TeamImportUploadView`** (`HostRequiredMixin`, `_LeagueScopedMixin`,
`FormView`)

- GET: renders `team/import_upload.html` with the upload form.
- POST:
  1. Validate `TeamImportUploadForm` (catches file-size errors client
     of parsing).
  2. Call `parse_teams_csv(uploaded_file, self.get_league())`.
  3. If `ParsedImport.file_errors` non-empty → re-render upload form
     with errors; do **not** touch the session.
  4. If any `ParsedRow.action == "error"` → render
     `team/import_preview.html` with the parse result; Confirm button
     is **not** rendered; do **not** stash anything in session. Host
     must fix the CSV and re-upload.
  5. Else stash the parsed payload under session key
     `f"team_import:{league.pk}"` (shape in §6.1) and render the
     preview with an enabled Confirm button.

**`TeamImportConfirmView`** (`HostRequiredMixin`, `_LeagueScopedMixin`,
`View`)

- POST-only. Executes the commit flow described in §6.3. Redirects to
  `team_list` on success (with a flash summary) or back to `team_import`
  on failure (with a flash naming the failing row).

---

## 4. Forms

All forms live in `core/forms.py`, next to the existing tournament /
league / stage forms.

### 4.1 `TeamForm`

```python
class TeamForm(forms.ModelForm):
    """Create or edit a team (same shape for both).

    ``league`` is set by the view, not the form: hidden fields would
    be tamperable via devtools; view-level assignment is the
    authoritative boundary.
    """

    class Meta:
        model = Team
        fields = [
            "name",
            "country",
            "start_number",
            "seed",
            "mentor_name",
            "mentor_email",
            "members",
        ]
        widgets = {
            "members": forms.Textarea(attrs={"rows": 4}),
        }
```

- Field order: identity (`name`, `country`), seeding (`start_number`,
  `seed`), then mentor/members PII block — matches the admin fieldset
  grouping in `core/admin.py`'s `TeamModelAdmin`.
- `country` uses `django-countries`' default widget (ISO-2 select),
  consistent with admin and the CSV parser's strict ISO-2 expectation.
- `members` renders as a 4-row `Textarea` — free text stored as-is
  (parent spec §5.1: may contain minor names, member-only).
- `external_ref` is **not** on the form. It is a JSON bag for ecosystem
  sync, populated by integrations (rcj-slot-manager, robocup-global)
  or the admin, not by hosts via the team form.
- Model-level uniqueness
  (`core_team_league_name_uniq`,
  `core_team_league_start_number_uniq`) surfaces via
  `ModelForm.validate_unique` at the usual time. The view catches the
  narrow concurrent-insert race window as described in §3.3.

### 4.2 `TeamImportUploadForm`

```python
class TeamImportUploadForm(forms.Form):
    """CSV upload form for bulk team import.

    Plain Form (not ModelForm) — the preview/confirm flow writes Team
    rows itself; this form only validates the upload.
    """

    csv_file = forms.FileField(
        label="CSV file",
        help_text="UTF-8 CSV with a header row. Max 1 MB, 500 rows.",
    )

    def clean_csv_file(self):
        f = self.cleaned_data["csv_file"]
        if f.size > 1024 * 1024:
            raise forms.ValidationError(
                "File too large (max 1 MB). Got %(size)s bytes.",
                params={"size": f.size},
            )
        return f
```

- Size cap enforced server-side in `clean_csv_file`. The row-count cap
  (500) is enforced inside `parse_teams_csv` because the form cannot
  know the row count without parsing.
- `accept="text/csv"` is added to the rendered `<input>` via the
  template (`accept` is an HTML hint; real enforcement is in
  `clean_csv_file` + the parser).

---

## 5. CSV parser module (`core/csv_import.py`)

Pure function. No DB writes, no session access, no request dependency.
Unit-testable in isolation (tests pass an `io.StringIO` and a
factory-made league; assert on the return value).

### 5.1 Return shape

```python
from dataclasses import dataclass, field

@dataclass
class ParsedRow:
    row_number: int                 # 1-based CSV row number
                                    # (header = row 1, first data = row 2)
    action: str                     # "create" | "update" | "error"
    data: dict                      # normalized field values
                                    # (country as ISO-2 upper, ints parsed, etc.)
    existing_pk: int | None         # set when action == "update"
    errors: dict[str, str] = field(default_factory=dict)
                                    # per-field errors when action == "error"

@dataclass
class ParsedImport:
    rows: list[ParsedRow]
    file_errors: list[str]          # whole-file errors: bad headers,
                                    # too many rows, too large, not UTF-8
    summary: dict                   # {"create": N, "update": M, "error": K}
```

### 5.2 Parse contract

```python
def parse_teams_csv(file_like, league: League) -> ParsedImport:
    ...
```

Steps (short-circuiting on whole-file errors):

1. **Decode.** Read as UTF-8. On decode failure →
   `file_errors=["File is not valid UTF-8."]`, empty `rows`.
2. **Parse CSV.** Python stdlib `csv.DictReader`. On `csv.Error` →
   `file_errors=["File is not valid CSV."]`, empty `rows`.
3. **Validate header.** Expected set: exactly `{name, country, seed,
   start_number, mentor_name, mentor_email, members}`. Missing or
   extra columns → `file_errors=["Missing columns: ...",
   "Unexpected columns: ..."]`, empty `rows`. All seven columns must
   be present, even if every cell in a column is blank.
4. **Row count.** > 500 data rows → `file_errors=["Too many rows (N).
   Max 500 per import."]`, empty `rows`.
5. **Per-row validation.** For each data row in CSV order:
   - Strip leading/trailing whitespace on every cell.
   - `name`: required, non-blank, max 120 chars.
   - `country`: required, non-blank; look up in
     `django_countries.Countries()` registry; case-insensitive match,
     normalized to upper (`"sk"` → `"SK"`). Invalid code → row error.
   - `start_number`, `seed`: blank → `None`; non-blank → parse as
     positive int; parse failure → row error.
   - `mentor_name`: optional, max 200 chars.
   - `mentor_email`: optional; when non-blank, `EmailValidator` applied.
   - `members`: optional, free text, max 4000 chars (sanity cap on the
     unbounded `TextField`).
   - Per-row errors collected into `errors` dict. If any errors →
     `action="error"`.
   - Classify non-error rows: look up
     `Team.objects.filter(league=league, name=data["name"]).first()` —
     hit → `action="update"`, `existing_pk=<pk>`; miss →
     `action="create"`.
6. **Within-file dup check.** Duplicate `name` across data rows →
   both flagged `action="error"` with
   `errors={"name": "Duplicate of row X in this file."}`. Same for
   non-null `start_number` collisions within the file.
7. **Summary tally.** Fill `summary` with counts per action.

### 5.3 Design decisions

- **Normalization happens in the parser, not the view.** `country`
  upper-cased, integers parsed, whitespace stripped — the view sees
  clean data. Single source of truth for "what counts as valid input."
- **Classification happens in the parser**, not deferred to commit.
  The preview page must tell the host exactly which rows are create
  vs update. The DB is re-read at commit time (§6.3) for race-window
  safety, but the parser's classification is what the host sees and
  confirms.
- **Whole-file errors short-circuit.** If headers are wrong or row
  count is over the cap, `rows` is empty — no point showing 800 rows
  of errors when the host's problem is "wrong file."
- **No "did you mean" suggestions.** Errors are factual ("Not a valid
  ISO-2 country code: 'GRM'"); we do not second-guess. YAGNI for v1.
- **Pure function; no mocking needed in tests.** Parser tests
  construct inputs via `io.StringIO`, call the function directly, and
  assert on `ParsedImport`.

---

## 6. CSV import flow (upload → preview → confirm)

### 6.1 Session stash

Key: `f"team_import:{league.pk}"`. Value: JSON-serialisable dict:

```python
{
    "league_pk": int,
    "uploaded_at": "YYYY-MM-DDTHH:MM:SS+00:00",  # ISO-8601 UTC
    "rows": [
        {
            "row_number": int,
            "action": "create" | "update",       # no error rows stashed
            "data": {...},                        # normalized values
            "existing_pk": int | None,
        },
        ...
    ],
    "summary": {"create": N, "update": M, "error": K},
}
```

- **Error rows are not stashed.** They cannot be committed and have
  nothing to promote; the preview renders them from the parser result
  directly. The stash holds only what the confirm view will consume.
- **Stash is keyed by league.** A host switching between leagues
  mid-import does not clobber state. Stale stashes (abandoned import
  on another league) sit in the session until it expires or until the
  host starts a new import on that league.
- **Session backend is DB** (parent spec §10.1). Payloads for 500-row
  imports are well under the practical size ceiling (~10 KB).

### 6.2 Preview page contract

After POST to `TeamImportUploadView`:

- **`file_errors` non-empty** → re-render upload form with errors, no
  stash.
- **Any `action == "error"` rows** → render preview with rows grouped
  (errors first, then updates, then creates); Confirm button is **not
  rendered**; no stash. Partial-commit with errors was explicitly
  ruled out — the host must re-upload a fixed file.
- **All rows non-error** → stash, render preview with Confirm button
  enabled.

Preview page shows the summary tally at the top (e.g. *"8 new, 4
updates, 0 errors"*), followed by a table of rows with per-row action
labels.

### 6.3 Confirm view contract

POST-only flow:

1. Read `request.session.get(f"team_import:{league.pk}")`.
   - Missing → redirect to `team_import` with a flash message:
     *"Import session expired; please re-upload."*
2. Inside `transaction.atomic()`:
   - Lock the league row:
     `League.objects.select_for_update().filter(pk=league.pk).get()`.
     Prevents a concurrent team create from racing with an upsert's
     start_number uniqueness check. Same pattern as the order-increment
     lock in `LeagueCreateView`.
   - For each stashed row (in CSV order):
     - `action="create"` → construct `Team(league=league, **data)`,
       call `full_clean()`, `save()`.
     - `action="update"` → fetch
       `Team.objects.select_for_update().get(pk=existing_pk,
       league=league)`; missing (row deleted between preview and
       confirm) → raise and abort. Otherwise apply only the
       **non-blank** fields from `data` (blank = "leave existing
       value alone"), `full_clean()`, `save()`.
3. On `IntegrityError`, `ValidationError`, or the missing-row error:
   the transaction rolls back. The stash is **cleared** (it is now
   stale). Redirect to `team_import` with a flash message naming the
   row and reason: *"Import failed at row 17 (team 'Robonauts'):
   start_number 42 is already used by another team."*
4. On success: clear the stash; redirect to `team_list` with a flash:
   *"Import complete: 8 created, 4 updated."*

### 6.4 Race windows considered

| Race | Outcome |
|---|---|
| Host A uploads; Host B edits team X via single-row form; A confirms. | A's upsert of X overwrites B's edit (last write wins). Acceptable — we're not building OCC on Team; audit log records both writes. |
| Host A uploads; another host deletes team X; A confirms. | A's update fetches by pk, gets `DoesNotExist`, transaction rolls back, stash cleared, host re-uploads. |
| Host A uploads; another host creates team "Y" matching one of A's create rows; A confirms. | A's create on Y collides on `(league, name)` unique; `IntegrityError` rolls back, stash cleared, host re-uploads. |
| Two tabs of the same host confirm simultaneously. | Both reads see the same DB-backed session payload; the second confirm hits `IntegrityError` on create, rolls back. First wins. |

### 6.5 CSRF

Confirm is POST-only with standard Django CSRF protection — no
middleware changes. The preview page's Confirm button is:

```html
<form method="post" action="{% url 'tournament:team_import_confirm' slug=tournament.slug abbrev=league.abbrev %}">
  {% csrf_token %}
  <button type="submit">Confirm import</button>
</form>
```

The file is not re-uploaded; the session holds the parsed payload.

---

## 7. Templates

### 7.1 File layout

```
templates/team/
  list.html            # team table, host chrome gated on can_edit
  form.html            # shared create / edit
  delete.html          # single-button confirmation
  import_upload.html   # upload form with instructions
  import_preview.html  # parsed rows + Confirm / Cancel
```

All five extend `templates/tournament/_base_tournament.html` — the
same frame used by the tournament / league / stage templates.

### 7.2 `team/list.html`

- Table columns: `Name`, `Country` (flag via `{{ team.country.flag }}`
  from `django-countries`), `Start #`, `Seed`.
- When `{% if can_see_member_fields %}` is true, two extra columns
  render: `Mentor`, `Members`. Header cells and body cells are both
  gated, so non-members see the shorter table (no empty columns).
- Per-row action buttons (Edit, Delete) gated on `{% if can_edit %}`.
- Page actions (New team, Import CSV) gated on `{% if can_edit %}`,
  placed in the page header.
- Empty-state: *"No teams yet. Add one manually or import a CSV."*
  (buttons shown only when `can_edit`).
- No drag handles or Sortable.js inclusion — teams do not reorder.

### 7.3 `team/form.html`

Thin wrapper around `{% include "tournament/_form_field.html" %}`
(introduced in #10). Groups fields into visual blocks matching the
admin fieldset order: identity → seeding → mentor/members.

### 7.4 `team/delete.html`

Standard `DeleteView` confirmation. Summary block shows cascade
context: *"This will delete team 'Robonauts'. This team is in N
stages and M matches."* (N from `team.stage_entries.count()`, M = 0
until #16).

Single "Delete team" POST button. Cancel link back to `team_list`.
`delete_error` context slot renders the `ProtectedError` message
when the POST branch caught it.

### 7.5 `team/import_upload.html`

- Instructions block: required columns, size caps (1 MB / 500 rows),
  country format (ISO-2), example snippet.
- File input with `accept="text/csv"`.
- Submit button: "Upload and preview".
- `file_errors` slot: re-rendered when the parser returned whole-file
  errors.

### 7.6 `team/import_preview.html`

- Summary banner: *"8 new, 4 updates, 0 errors"* — coloured badges.
- If any error rows: red warning banner — *"Fix the errors in your
  CSV and re-upload. You cannot confirm an import with errors."* —
  Confirm button **not rendered**.
- Else: Confirm button rendered as a POST form to
  `team_import_confirm`.
- Table of rows:
  - Columns: `Row`, `Action` (badge), `Name`, `Country`, `Start #`,
    `Seed`, `Mentor`, `Members`.
  - Error rows: red background, `errors` dict rendered as a
    comma-joined string under the row.
  - Update rows: yellow-tinted; Action cell reads "Update #123"
    (link to `team_edit` for the existing team so the host can see
    what is about to change).
  - Create rows: green-tinted; Action reads "New".
- Cancel link → `team_list`. Abandons the stash passively; stash GC
  happens on next import or session expiry.

### 7.7 No `base.html` change

This issue adds no new global JavaScript dependency. Sortable.js
(added in #11) stays; no new CDN include.

---

## 8. Audit-log registration

`core/models.py` gains, at module bottom (after
`auditlog.register(Stage)` from #11):

```python
auditlog.register(Team)  # noqa: E402
```

No migration — `django-auditlog` stores change history in its own
`auditlog_logentry` table which was created by #10's migrations.

Issue #38 ("django-auditlog integration") originally listed `Team`
among its targets. Registering here shrinks its scope by one model
(Stage was already shrunk by #11). The PR body for #12 calls this
out explicitly. Remaining #38 targets (Match, StageEntry, Referee,
ApiToken) are unchanged.

---

## 9. Acceptance criteria mapping + parent-spec deviations

### 9.1 AC coverage

| AC | Covered by |
|---|---|
| #1 — Host can add/edit/delete Teams within a League. | §3.3 `TeamCreateView` / `UpdateView` / `DeleteView`; §10.3 view tests. |
| #2 — CSV import at `/t/<slug>/leagues/<abbrev>/teams/import/` with preview screen + row-level errors; commits only after confirm. | §2 URLs; §6 upload → preview → confirm flow; §7.5–7.6 templates; §10.4 flow tests. |
| #3 — CSV columns: `name, country, seed, start_number, mentor_name, mentor_email, members`. | §5.2 header validation; §10.2 parser tests. |
| #4 — Editor role cannot add/edit/delete teams. | §3.1 `HostRequiredMixin` on all mutating views; §10.3 editor=403 tests. |
| #5 — Delete blocked if team has StageEntry or Match rows (PROTECT). | §3.3 `TeamDeleteView.post` `ProtectedError` catch; §10.3 delete-with-entry test. Match half deferred to #16 — the catch activates automatically when #16 ships. |

### 9.2 Parent-spec deviations

- **Editor does NOT edit teams.** Parent spec §10.3 role matrix
  (around line 795) lists Editor as ✓ for "Edit Leagues / Stages /
  Venues / Teams / Referees". The issue AC and the #11 pattern
  already invalidate that row for leagues/stages; this spec extends
  the correction to teams. The correct read of §10.3 is that
  editors enter match results; all core config CRUD (Tournament,
  League, Stage, Team, Venue) is host-only in Phase 1. The parent
  spec line is documentation drift that predates the member-only
  PII carve-out in §5.1 (`mentor_name`, `mentor_email`, `members`);
  a follow-up edit should reconcile it.
- **Blank CSV cells on upsert = leave existing alone.** Parent spec
  doesn't specify import semantics beyond the column list. This
  spec picks sparse-update explicitly (§5.2 step 5). To clear a
  field, the host uses the single-row edit view. Rationale: CSV
  round-trips often drop unused columns; interpreting blank as
  "wipe this" surprises hosts and is hard to undo.
- **CSV `country` is strict ISO-2.** Parent spec declares
  `Team.country` as ISO-2 alpha (upgraded to `CountryField` in #7).
  The CSV parser accepts ISO-2 codes only — not display names ("SK"
  but not "Slovakia"). Rationale: strict, language-independent,
  short. Invalid codes become row errors in the preview.
- **No CSV column for `external_ref`.** AC #3 does not include it.
  Hosts would be able to wire `rcj-slot-manager` IDs in bulk if it
  were exposed; deferred until a concrete ecosystem-sync workflow
  appears. The JSON field remains writable via admin / direct ORM.

### 9.3 Known limitations (deliberate v1 cuts)

- **Re-upload on error.** The preview has no inline row editor; on
  row errors the host fixes the CSV locally and re-uploads. A later
  issue can add row-editing UI if hosts push back.
- **No CSV export.** The host cannot download the current roster
  as CSV (useful for bulk-edit round-trips). Deferred;
  `/t/<slug>/export/` (parent spec §15) covers this at the
  tournament level.
- **No dry-run API endpoint.** Import is host-UI only. Avoids a
  second permission model around team editing and keeps #31's DRF
  work independent.
- **No undo.** An accidental confirmed import is only recoverable
  via audit log review. Acceptable v1: the preview summary + the
  "errors block confirm" rule should catch most mistakes; audit
  log provides post-hoc traceability.
- **Session stash, not persistent draft.** An import preview does
  not survive session expiry or logout. Persistent draft + resume
  is out of scope for v1. Rationale: imports are fast; host
  re-uploading is cheap.

---

## 10. Testing

All new tests use `pytest-django` + `factory_boy` and live under
`core/tests/`.

### 10.1 `test_team_forms.py`

- `TeamForm` saves a minimal team with only `name` + `country`;
  optional fields default to empty/None.
- `TeamForm` rejects blank `name`, blank `country`, invalid
  `country` code.
- `TeamForm.validate_unique` surfaces `(league, name)` collision as
  a form error.
- `TeamForm.validate_unique` surfaces non-null `(league,
  start_number)` collision as a form error.
- `TeamForm` does not expose `league` or `external_ref` — asserts
  on `form.fields.keys()`.
- `TeamImportUploadForm` rejects files > 1 MB with a field error.

### 10.2 `test_csv_import.py` — pure parser tests

Construct inputs via `io.StringIO`, call `parse_teams_csv` directly.
No HTTP client. Tests cover:

- Happy path — 3 new rows, `summary={"create": 3, "update": 0,
  "error": 0}`.
- Missing column in header → `file_errors` names it, `rows` empty.
- Unknown column in header → `file_errors` names it, `rows` empty.
- Non-UTF-8 file → `file_errors=["File is not valid UTF-8."]`.
- Malformed CSV (unterminated quote) → `file_errors` non-empty,
  `rows` empty.
- 501 data rows → `file_errors` names the cap, `rows` empty.
- Invalid country code (`"GRM"`) → row error.
- Blank `name` → row error.
- Blank `country` → row error.
- `start_number` non-integer → row error.
- Invalid `mentor_email` → row error.
- Blank `start_number` / `seed` → parsed as `None`, row classified.
- Within-file duplicate `name` → both rows flagged as error.
- Within-file duplicate non-null `start_number` → both rows flagged.
- Existing team in league with matching `name` → `action="update"`,
  `existing_pk` set.
- New `name` not in DB → `action="create"`.
- Leading/trailing whitespace stripped.
- `country` code `"sk"` accepted, normalized to `"SK"`.

### 10.3 `test_team_views.py` — list / create / update / delete

For each view:

- Anonymous on private tournament: 404 (leak-free).
- Anonymous on public tournament: 200 for list; login redirect for
  create/update/delete.
- Authenticated non-member on private: 404.
- Editor (non-host) member: 200 on list (chrome absent because
  `can_edit=False`); 403 on create/update/delete.
- Host: 200 / 302 on all.

Specific cases:

- List shows mentor/members columns for members (editors + hosts);
  hides them for anonymous viewers of a public tournament.
- Create: happy path creates a team, redirects to list.
- Create: `(league, name)` collision re-renders form with field error.
- Create: `(league, start_number)` collision re-renders with field
  error.
- Update: URL `pk` from a different league → 404.
- Update: happy path updates and redirects.
- Delete: happy path deletes and redirects.
- Delete: team with a `StageEntry` → `ProtectedError` caught, page
  re-rendered with error message; team still exists.
- Delete: HTTP DELETE method returns 405 (bypass-guard assertion,
  mirrors the #11 pattern for League/Stage delete).

### 10.4 `test_team_import_views.py` — upload + confirm flow

- GET upload view: host 200, editor 403, anonymous on private 404.
- POST valid CSV: renders preview, session key
  `team_import:<league.pk>` populated, summary shown.
- POST file with header errors: re-renders upload form, no session
  key.
- POST file with row errors: preview page rendered without stash,
  Confirm button not rendered, error rows highlighted.
- POST confirm without prior upload (stale session): redirect to
  upload with flash.
- POST confirm happy path: commits all rows, clears session key,
  redirects to team list with success flash; DB state matches
  preview classification.
- POST confirm when a `create` row now collides (simulate concurrent
  insert): transaction rolls back, session key cleared, redirect to
  upload with error flash naming the row. Pre-existing DB state
  unchanged (no partial commit).
- POST confirm when an `update` row's pk was deleted since preview:
  same rollback + error flash.
- POST confirm: blank cells on an `update` row leave existing field
  values untouched (sparse update).
- POST confirm: two tabs racing — exactly one succeeds, the other
  rolls back.
- Auditlog: each committed row produces a LogEntry with
  `action=create` or `action=update`.

### 10.5 `test_auditlog_registration.py`

One new smoke test: creating a `Team` via admin produces a LogEntry
with `action=create`. Mirrors the existing League / Stage smoke
tests from #11.

---

## 11. Dependencies and follow-ups

**Depends on (already shipped):**

- #7 — `Team` model with `(league, name)` and partial `(league,
  start_number)` uniqueness; PROTECT on `StageEntry.team`.
- #9 — `HostRequiredMixin`, `PublicOrMemberMixin`,
  `_TournamentScopedMixin`.
- #10 — base templates (`base.html`, `_base_tournament.html`,
  `_form_field.html`), `tournament_urls.py`.
- #11 — `_LeagueScopedMixin`, `LeagueDetailView` (the hub this
  spec's `team_list` link hangs off), CSRF + POST patterns for
  mutating views, auditlog registration pattern.

**Unblocks:**

- #14 — StageEntry management. Entries are scoped to a stage; the
  URL pattern will be
  `/t/<slug>/leagues/<abbrev>/stages/<int:pk>/entries/`. #14's
  "add teams to stage" UI uses the Team list filtered by the
  stage's league.
- #16 — Match model. When #16 ships, `Match.team*` FKs with
  `on_delete=PROTECT` activate the second half of this spec's
  delete-protection; the `ProtectedError` catch in
  `TeamDeleteView` surfaces matches as a blocker without further
  view changes.
- #30 — public read views. The Team model's public/member field
  split (parent spec §5.1) renders here at the member level; #30
  adds the anonymous-public rendering.

**Scope reduction in other tickets:**

- #38 loses `Team` from its registration list (registered here).
  Remaining #38 targets: Match, StageEntry, Referee, ApiToken.
