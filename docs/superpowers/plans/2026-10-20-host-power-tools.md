# Host Power Tools Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ship a host-only Activity log scoped to one tournament, a referee CSV/JSON bulk import, and per-user saved filters on the Teams and Referees lists.

**Architecture:** One new module `core/audit.py` owns all audit scoping. Every audited model is registered through it, with a dotted path to its tournament. A hook stamps `additional_data["tournament_id"]` on every `LogEntry`, and a `pre_save` guard refuses any entry without one. The Activity page is a plain filtered query on that key. The referee import copies the existing team import (a pure parser, an upload/preview view, a confirm view). Saved filters use a generic `UserPreference` row and a shared filter-bar partial.

**Tech Stack:** Django 6, django-auditlog 3.4.1, pytest + pytest-django + factory_boy, Bootstrap utility classes + `static/css/rcj-theme.css`, vanilla JS.

**Spec:** `docs/superpowers/specs/2026-10-20-host-power-tools-design.md`

## Global Constraints

- Every `LogEntry` written by app code carries an integer `additional_data["tournament_id"]`. If it is missing, raise `AuditScopeError` and the surrounding save fails.
- No backfill. Entries without `tournament_id` that were written before this ships are never shown.
- Activity: hosts of this tournament only (`HostRequiredMixin`). The URL is `/t/<slug>/activity/` and the sidebar label is "Activity".
- Referee-app submissions show as "Referee app link for <match code> (issued by <creator email>)".
- Import availability format: `2027-03-20 09:00-17:00`, several windows separated by `;`, overnight written `2027-03-20 22:00 - 2027-03-21 02:00`, in the tournament's time zone. Anything else is a row error.
- Import: any error row blocks the whole file. An overwrite needs a confirmation tick that the server checks. An overwrite replaces leagues, windows and conflicts.
- Saved filters are automatic, with no Save button. A restored filter shows "Showing your saved filter · from <relative time>", removable chips, and a "Clear filters" button. The sidebar shows a dot on every list that has a filter.
- Copy: use "Activity", "Import CSV", "Download a ready-made template", "What goes in each column", "Yes, overwrite these N referees" exactly as written here.
- Run tests with `UV_PYTHON=/opt/homebrew/bin/python3.14 uv run pytest …` (a fresh worktree otherwise picks the free-threaded 3.14t).
- Commit messages use Conventional Commits, with a body as in the user's CLAUDE.md. Never add AI attribution.

## Review Focus

1. **Callers that pass their own `additional_data`** (`match_reopen` passes `{"event": "match_reopen"}`). auditlog's `setdefault` skips the hook, so the tournament tag is silently lost. Expected: the entry still gets `tournament_id`. Tested in Task 1 (`test_log_change_merges_extra_data`) and Task 2 (`test_reopen_entry_is_scoped`).
2. **Cascade deletes.** Deleting a League cascades to Teams/Stages/Matches, and the parents are gone by `post_delete`. Expected: every delete entry is still scoped. Tested in Task 1 (`test_cascade_delete_entries_are_scoped`).
3. **Excel CSVs:** BOM, `;` as the separator in some locales, trailing spaces, mixed-case names. Expected: BOM and spaces are tolerated; a `;`-separated file gives a clear file error, not 30 row errors. Tested in Task 5.
4. **A saved filter pointing at a deleted league, or at a league the user can no longer see.** Expected: that part of the filter is dropped silently and the page renders. Tested in Task 7.
5. **A tournament-B object id in a tournament-A Activity filter** (URL tampering). Expected: it is ignored, and nothing from B ever appears. Tested in Task 4.

---

## File Structure

| File | Responsibility |
|---|---|
| `core/audit.py` (new) | `AuditScopeError`, `audit_scope`, `audit_register`, `tournament_id_for`, `log_change`, `log_bulk`, `pre_save`/`pre_delete` receivers |
| `core/migrations/00xx_logentry_tournament_index.py` (new) | Postgres-only expression index |
| `core/models.py:561`, `soccer/models/__init__.py:66-75` | registrations via `audit_register` |
| `rescue/models.py` (end of file) | register rescue models |
| `soccer/services/match_writes.py:94` | `log_result_change` delegates to `log_change` |
| `core/views/activity.py`, `core/activity.py` (new) | view + CSV; pure humanising/filter helpers |
| `templates/activity/list.html` (new) | Activity page |
| `core/referee_import.py` (new) | pure CSV/JSON parser + assignment check |
| `core/views/referee_import.py` (new), `templates/referee/import_upload.html`, `import_preview.html`, `static/referee_import_template.csv` (new) | import UI |
| `core/models.py` (`UserPreference`), `core/saved_filters.py` (new) | preference store + filter state service |
| `templates/_saved_filter_bar.html`, `static/js/saved_filters.js` (new), CSS in `static/css/rcj-theme.css` | shared filter bar UI |

---

### Task 1: Audit scoping foundation

**Files:**
- Create: `core/audit.py`, `core/tests/test_audit_scope.py`, `core/migrations/00xx_logentry_tournament_index.py`
- Modify: `core/models.py:561-562`, `soccer/models/__init__.py:66-75`, `rescue/models.py` (append), `soccer/services/match_writes.py:94-103`, `soccer/views/match_edit.py:415-420`

**Interfaces:**
- Produces:
  - `class AuditScopeError(Exception)`
  - `audit_scope(model: type[Model], *, tournament: str) -> None`: records the path and installs `model.get_additional_data`. `tournament` is `"self"` or a `__`-separated FK path ending at the tournament FK, e.g. `"league__tournament"`. Raises `ImproperlyConfigured` if the model already defines `get_additional_data` or is already scoped.
  - `audit_register(model, *, tournament: str, **auditlog_kwargs) -> None`: `audit_scope` + `auditlog.register(model, **auditlog_kwargs)`.
  - `tournament_id_for(obj) -> int`: walks the path; uses `<last>_id` on the final hop (no query for the tournament itself). Raises `AuditScopeError` for unscoped models or a `None` result.
  - `log_change(obj, *, action: int, actor=None, changes: dict, extra: dict | None = None) -> LogEntry`: always sets `additional_data={**extra, "tournament_id": tournament_id_for(obj)}`. Raises `AuditScopeError` if `extra` contains `tournament_id`.
  - `scoped_models() -> dict[type[Model], str]`
- Paths to register:
  - `Tournament: "self"`
  - `League: "tournament"`
  - `Stage`, `Team`, `LeagueInspectionProfile`: `"league__tournament"`
  - `StageEntry`, `StageRound`, `Match`, `RescueMap`, `RescueRun`: `"stage__league__tournament"`
  - `Robot`: `"team__league__tournament"`
  - `Module`, `ScheduleTemplate`, `Referee`, `RescueRound`, `RescueField`: `"tournament"`
  - `Inspection`, `RobotPhoto`: `"robot__team__league__tournament"`
  - `InspectionMeasurement`: `"inspection__robot__team__league__tournament"`
  - `RefereeAvailability`, `RefereeLeagueEligibility`, `RefereeTeamConflict`: `"referee__tournament"`
  - `MatchReferee`: `"match__stage__league__tournament"`
  - `MatchCapabilityToken` (`audit_scope` only, not registered): `"match__stage__league__tournament"`

- [ ] **Step 1: Write the failing tests** in `core/tests/test_audit_scope.py`:
  - `test_every_registered_model_is_scoped`: `set(auditlog.get_models()) <= set(scoped_models())`, and `MatchCapabilityToken in scoped_models()`.
  - `test_create_update_delete_are_stamped` (parametrized over the core, soccer, referee and rescue factories, including `RefereeFactory`, `RefereeAvailabilityFactory`, `MatchRefereeFactory`, `RescueRunFactory`): every `LogEntry.objects.get_for_object(obj)` entry has `additional_data["tournament_id"] == <tournament>.pk`. After `obj.delete()` the DELETE entry is stamped too.
  - `test_cascade_delete_entries_are_scoped`: a league with a team, a stage and a match. `league.delete()`. Every DELETE entry created has `tournament_id == tournament.pk`.
  - `test_unscoped_entry_is_refused`: `LogEntry.objects.log_create(<unscoped model instance, e.g. a Region>, action=CREATE, changes={})` raises `AuditScopeError`, and inside `transaction.atomic()` the change is rolled back.
  - `test_moving_object_to_other_tournament_raises`: setting `team.league` to a league in another tournament and calling `save()` raises `AuditScopeError` (implemented as a `pre_save` receiver for scoped models that compares `tournament_id_for(instance)` with the stored row's when `pk` is set).
  - `test_log_change_merges_extra_data`: `log_change(match, action=UPDATE, changes={}, extra={"event": "x"})`. The entry has both `event` and `tournament_id`. Passing `extra={"tournament_id": 1}` raises `AuditScopeError`.
- [ ] **Step 2: Run** `uv run pytest core/tests/test_audit_scope.py -v`. Expected: FAIL (import error).
- [ ] **Step 3: Implement `core/audit.py`.**
  - Guard: a `pre_save` receiver on `auditlog.models.LogEntry` raises `AuditScopeError` when `not instance.pk` and `additional_data.get("tournament_id")` is not an int.
  - Deletes: a single global `pre_delete` receiver. For senders in `scoped_models()`, it caches `instance._audit_tournament_id = tournament_id_for(instance)`. The hook prefers the cached value. Django's collector sends every `pre_delete` before any row goes, so cascades resolve.
  - Replace both `auditlog.register` loops with `audit_register` calls (keep the existing `test_auditlog_registration.py` passing). Add the referee, `MatchReferee` and rescue registrations.
  - `log_result_change(match, before, actor, **extra)` becomes a call to `log_change(match, action=UPDATE, actor=actor, changes=changes, extra=extra.get("additional_data"))`. Its keyword stays `additional_data=` so callers are unchanged.
  - Change the token revoke `log_create` at `match_edit.py:415` to `log_change`.
- [ ] **Step 4: Migration.** A `RunPython` that runs only when `schema_editor.connection.vendor == "postgresql"`: `CREATE INDEX IF NOT EXISTS core_logentry_tournament_ts ON auditlog_logentry ((additional_data -> 'tournament_id'), "timestamp" DESC)`. The reverse drops it. Dependency: `("auditlog", "0017_add_actor_email")`.
- [ ] **Step 5: Run** `uv run pytest core/tests/test_audit_scope.py -v`, then the full suite `uv run pytest -n auto`. Expected: all PASS. Any failure from the guard points to a missed `log_create` caller; route it through `log_change`.
- [ ] **Step 6: Commit** `feat(audit): tie every log entry to its tournament`.

### Task 2: Record bulk writes on audited models

**Files:**
- Modify: `core/audit.py`, `core/views/ordering.py:32-39`, `core/views/stage_entry.py:252-274`, `soccer/scheduling.py:330-334`, `soccer/fixtures/common.py:83-86`, `soccer/services/auto_seed.py:210-225`, `soccer/catigoal/committer.py:372,391`, `rescue/views.py:960`
- Test: `core/tests/test_audit_bulk.py`

**Interfaces:**
- Produces: `log_bulk(objs: Iterable[Model], *, action: int, actor=None, changes_for: Callable[[Model], dict], extra: dict | None = None) -> list[LogEntry]`. One entry per object (so per-object filters work), each via `log_change`. `objs` must have primary keys; for `bulk_create`, use the returned list (Postgres sets pks; on SQLite, re-fetch the created rows).
- Actor: views pass `request.user`; services take an `actor=None` keyword and their callers pass it.

- [ ] **Step 1: Failing tests.** Each test drives the real view or service and asserts the expected entries exist with the right `tournament_id` and `changes`:
  - `test_reorder_leagues_logs_order_change`: changes `{"order": [old, new]}` for each moved row only.
  - `test_bulk_copy_entries_logs_create_per_entry`
  - `test_autoplace_reset_logs_cleared_schedule`
  - `test_freeze_logs_frozen_at`
  - `test_auto_seed_logs_entries`
  - `test_catigoal_new_matches_logged`
  - `test_rescue_run_import_logs_create_per_run`
  - `test_reopen_entry_is_scoped`
- [ ] **Step 2: Run** the tests. Expected: FAIL (no entries).
- [ ] **Step 3: Implement `log_bulk`** and call it at each site, inside the existing `atomic()` blocks. Remove the "deliberately skips auditlog" docstring line in `stage_entry.py`. Changes to `external_ref` only (catigoal `:372`) are logged too.
- [ ] **Step 4: Run** `uv run pytest core/tests/test_audit_bulk.py`, then the full suite. Expected: PASS.
- [ ] **Step 5: Commit** `feat(audit): record bulk writes in the change log`.

### Task 3: Mark referee-app submissions

**Files:**
- Modify: `soccer/api/views.py:309-320` (`_commit`), `soccer/services/match_writes.py:106`
- Test: `soccer/tests/test_api_audit_token.py`

**Interfaces:**
- `commit_match_result_cas(..., extra: dict | None = None)` passes `extra` through to `log_result_change(additional_data=extra)`.
- The API passes `extra={"via_token": {"id": token.pk, "match": match.code}}`.

- [ ] **Step 1: Failing test** `test_token_submission_stamps_via_token`: submit a result through the API with a live token (copy the setup from the existing API tests). The newest entry for the match has `additional_data["via_token"] == {"id": token.pk, "match": match.code}`, `actor == token.created_by`, and `tournament_id` set.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the test and `soccer/tests` (API tests). Expected: PASS.
- [ ] **Step 5: Commit** `feat(audit): mark referee-app submissions`.

### Task 4: Activity page (#40)

**Files:**
- Create: `core/activity.py`, `core/views/activity.py`, `templates/activity/list.html`, `core/tests/test_activity_views.py`
- Modify: `core/tournament_urls.py` (add `path("activity/", ..., name="activity")` and `path("activity.csv", ..., name="activity_csv")`), `templates/_sidebar.html` (an "Activity" item under `nav_can_edit_tournament`, after Mail, icon `☰`)

**Interfaces:**
- `core/activity.py`:
  - `ActivityFilter` dataclass (`actor_id: int | None`, `kind: int | None` (a ContentType pk), `date_from: date | None`, `date_to: date | None`), plus `ActivityFilter.from_query(querydict, tournament) -> ActivityFilter`, which drops invalid values silently.
  - `activity_queryset(tournament, flt) -> QuerySet[LogEntry]`: `LogEntry.objects.filter(additional_data__tournament_id=tournament.pk)`, then the filters. Dates are whole days in the tournament time zone. Ordered by `-timestamp, -pk`, with `select_related("actor", "content_type")`.
  - `who_label(entry) -> str`: the actor's email, or "Referee app link for {match} (issued by {email})" when `via_token` is set, or "System" when there is no actor.
  - `change_rows(entry) -> list[tuple[str, str, str]]` as (field label, old, new), from `entry.changes_display_dict`.
  - `filter_choices(tournament) -> dict` with `actors` (distinct actors that appear in this tournament's entries) and `kinds` (distinct content types, labelled by `verbose_name`).
- Views: `ActivityListView(HostRequiredMixin, ListView)`, `paginate_by = 50`. `ActivityCsvView(HostRequiredMixin, View)` streams every filtered row (no paging) with columns `when, who, action, kind, object, changes`, where `changes` reads `field: old → new; …`. `when` is ISO 8601 in the tournament time zone.

- [ ] **Step 1: Failing tests:**
  - `test_host_sees_only_own_tournament`: changes in tournaments A and B; the A host's page lists only A's.
  - `test_access_matrix`: host 200; editor 403; viewer 403; anon on a private tournament 404; anon on a public one redirects to login.
  - `test_filters_by_actor_kind_and_dates`
  - `test_foreign_ids_in_filter_ignored`: `?who=<B user>&what=<bogus>` returns A's rows or none, never B's.
  - `test_deleted_team_still_listed`
  - `test_referee_app_label`: the `via_token` entry renders "Referee app link for IR#1:3 (issued by …)".
  - `test_csv_matches_filtered_rows`: content type `text/csv`, the header row, and the same count as the filtered page total.
  - `test_pre_launch_entries_hidden`: a `LogEntry` row inserted with `bulk_create` and no `tournament_id` is not shown.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement** the helpers, views and template. Match mockup screen 1 (`bundle-a-v3.html`): filter row (Who/What/From/To, Filter, Clear), table When/Who/What/Change, old values struck through (`.diff-old`), new values bold, action pill (`ok` created, `mute` updated, `warn` deleted), "Download CSV" in `tournament_actions` that carries the current query string. Add `.diff-old`/`.diff-new` to `rcj-theme.css`.
- [ ] **Step 4: Run** the tests. Expected: PASS. Take a screenshot of the page with demo data (see the `run` skill and the local browser memory: port 8001).
- [ ] **Step 5: Commit** `feat(activity): add host activity log with filters and CSV (#40)`.

### Task 5: Referee import parser

**Files:**
- Create: `core/referee_import.py`, `core/tests/test_referee_import_parser.py`

**Interfaces:**
- Reuse `ParsedRow` and `ParsedImport` from `core/csv_import.py` (import them; don't redefine).
- `COLUMNS = ("first_name", "last_name", "active", "position", "eligible_leagues", "available_windows", "cannot_host")`. `first_name` and `last_name` are required; the other columns may be missing from the header.
- `parse_referee_file(file_like: IO[bytes], filename: str, tournament) -> ParsedImport`: `.json` is a JSON array of objects with the same keys; anything else is parsed as CSV (`utf-8-sig`). `MAX_ROWS = 500`.
- `parse_windows(text: str, tz: ZoneInfo) -> list[tuple[datetime, datetime]]`: raises `ValueError(<message>)`. Grammar, per `;`-separated item: `YYYY-MM-DD HH:MM-HH:MM` or `YYYY-MM-DD HH:MM - YYYY-MM-DD HH:MM`, with spaces around `-` optional.
- `normalize_name(s) -> str`: `" ".join(s.split()).casefold()`. Accents are kept.
- `row.data` holds JSON-serialisable values: `first_name`, `last_name`, `active: bool`, `position: int | None`, `league_ids: list[int]`, `windows: list[[iso, iso]]`, `conflict_team_ids: list[int]`. `row.action` is `"create"`, `"update"` or `"error"`; `row.existing_pk` is set on update. For an update, `row.diff` (a new optional attribute, default `{}`) holds human-readable before→after for leagues, windows and can't-referee teams.
- `assignment_problems(referee: Referee, data: dict) -> list[str]`: for each of the referee's `match_assignments` whose match has `status == SCHEDULED`, check the proposed `data` against the rules in `MatchReferee._first_problem`: active; eligible for `match.stage.league_id`; a proposed window covers `[scheduled_start, scheduled_start + effective_match_duration(match)]`; no conflict with either team. Message format: `"{full name} is assigned to {match.code} but would no longer be {reason}"`. Completed/forfeited matches are history and are not checked.

- [ ] **Step 1: Failing tests:**
  - `test_valid_row_creates`
  - `test_existing_name_is_update_case_and_space_insensitive`: `"jonas  weber"` matches `Jonas Weber`; `Jonas Wéber` does not.
  - `test_two_existing_matches_is_error`
  - `test_duplicate_name_in_file_is_error`
  - `test_unknown_league_lists_valid_codes`: message `unknown league "XYZ". This tournament has IR, VIS, …`.
  - `test_unknown_or_ambiguous_team`: a team name found in two leagues is an error.
  - `test_windows_grammar`: same-day, multiple, overnight; `"17:00-09:00"` gives "ends before it starts"; garbage gives a format error naming the expected format; a window outside the tournament dates is an error.
  - `test_blank_active_is_true_and_blank_position_is_none`
  - `test_bom_and_trailing_spaces_tolerated`
  - `test_semicolon_separated_file_gives_one_file_error`: a header of `first_name;last_name;…` gives `file_errors == ["File looks semicolon-separated; save it as comma-separated CSV."]`.
  - `test_json_array_parsed_like_csv`; `test_json_not_array_is_file_error`
  - `test_assignment_problems_block_overwrite`: Mia is assigned to scheduled IR#1:3; the file drops IR; row error `Mia Schulz is assigned to IR#1:3 but would no longer be eligible for IR`. Same pattern for the inactive / window / conflict cases. A completed match is not reported.
- [ ] **Step 2: Run** `uv run pytest core/tests/test_referee_import_parser.py`. Expected: FAIL.
- [ ] **Step 3: Implement.** Pure: no writes. Batch the lookups (one query each for leagues, teams and existing referees).
- [ ] **Step 4: Run.** Expected: PASS.
- [ ] **Step 5: Commit** `feat(referees): parse referee import files (#43)`.

### Task 6: Referee import views

**Files:**
- Create: `core/views/referee_import.py`, `templates/referee/import_upload.html`, `templates/referee/import_preview.html`, `static/referee_import_template.csv`, `core/tests/test_referee_import_views.py`
- Modify: `core/tournament_urls.py` (`referee_patterns`: `import/` → `referee_import`, `import/confirm/` → `referee_import_confirm`), `templates/referee/list.html` ("Import CSV" `btn-outline-secondary` before "New referee", hosts only), `core/forms/referee.py` (`RefereeImportUploadForm`, field `file`, 1 MB cap, accepts `.csv` and `.json`)

**Interfaces:**
- Consumes `parse_referee_file` and `assignment_problems` from Task 5, and `log_change` comes in implicitly through the signals.
- Session key `f"referee_import:{tournament.pk}"`. The stash looks like the team import's, plus `overwrite_count`.
- Confirm POST: if `overwrite_count > 0`, the POST must include `confirm_overwrite=on`; otherwise re-render the preview with an error and write nothing. In one `transaction.atomic()` with `select_for_update` on the tournament row: create or update the `Referee` (an update keeps `notes` and `user`; `position` comes from the file), then delete and recreate eligibility, availability and conflicts. Re-run `assignment_problems` under the lock; any problem aborts with a flash message and no writes.

- [ ] **Step 1: Failing tests:**
  - `test_upload_preview_and_confirm_creates`: rows exist with leagues, windows and conflicts.
  - `test_errors_block_confirm`: no stash; confirm says the session expired.
  - `test_overwrite_requires_tick`: without `confirm_overwrite` nothing changes; with it, the referee's leagues, windows and conflicts equal the file's and `notes` is unchanged.
  - `test_assignment_conflict_detected_at_confirm`: an assignment made between preview and confirm aborts the import.
  - `test_host_only`: editor 403.
  - `test_import_is_audited`: entries for the created referees carry `tournament_id`.
  - `test_template_download`: `static/referee_import_template.csv` has the header `COLUMNS` and two example rows.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement** the views and templates to match the mockups:
  - Upload page (`bundle-a-v3.html` screen 2a): explanation; file field; a "Not sure about the format?" line with a "↓ Download a ready-made template" button; a collapsed `<details>` "What goes in each column" with the friendly names (First name/Last name required; Active yes/no, blank = yes; Position optional; Leagues = league codes; Available = optional, e.g. `2027-03-20 09:00-17:00`; Can't referee = optional team names). No raw column list or CSV text on the page.
  - Preview page (`bundle-a-v4.html` "Import: overwrite confirmation"): badges for new / will be overwritten / errors; an error row under each bad row; a yellow `.confirm-box` listing each overwrite with its `row.diff` and the warning "Anything added to these referees by hand in the app and missing from the file will be removed."; a checkbox "Yes, overwrite these N referees"; the Import button disabled until it is ticked (small inline JS; the server checks anyway). Add `.confirm-box` to `rcj-theme.css`.
- [ ] **Step 4: Run** the tests, then screenshot both pages.
- [ ] **Step 5: Commit** `feat(referees): bulk import referees from CSV or JSON (#43)`.

### Task 7: Preference store and saved-filter service

**Files:**
- Modify: `core/models.py` (add `UserPreference`), `core/context_processors.py:_tournament_context`
- Create: `core/saved_filters.py`, migration, `core/tests/test_saved_filters.py`

**Interfaces:**
- `UserPreference(user FK CASCADE, tournament FK CASCADE, key CharField(64), value JSONField(default=dict), updated_at auto_now)`, unique on `(user, tournament, key)`. Not audited (personal UI state); add it to an explicit `AUDIT_EXEMPT` tuple in `core/audit.py` so the registry test documents the exemption.
- `FilterSpec` dataclass: `key: str` (e.g. `"referees"`, `"teams"`), `fields: dict[str, Callable[[str], object | None]]`. Each field is a cleaner that returns `None` when the value is invalid or no longer visible.
- `resolve_filters(request, tournament, spec) -> FilterState`, where `FilterState` has `values: dict`, `restored: bool`, `saved_at: datetime | None` and `clear_url: str`. Rules:
  - Any spec field present in GET means a deliberate choice: clean it, save the non-empty values (delete the row if all are empty), `restored=False`.
  - `?clear=1`: delete the row and return empty values.
  - Otherwise, for an authenticated user, load the row, clean every value (drop invalid ones and re-save if anything was dropped), `restored = bool(values)`.
  - Anonymous users: GET only, never saved.
- The context processor adds `nav_filtered_lists: set[str]` (one query: the keys with a non-empty value for this user and tournament).

- [ ] **Step 1: Failing tests:**
  - `test_choice_is_saved_and_restored_after_relogin`: GET `?league=<id>`; a new client logs in as the same user; GET bare; `restored is True`, values equal.
  - `test_clear_deletes`
  - `test_deleted_league_dropped_silently`
  - `test_anonymous_not_saved`
  - `test_nav_filtered_lists`
  - `test_preferences_are_per_tournament`
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run.** Expected: PASS.
- [ ] **Step 5:** No commit yet; Task 8 completes the deliverable for #263.

### Task 8: Filter bar on Referees and Teams (#263)

**Files:**
- Create: `templates/_saved_filter_bar.html`, `static/js/saved_filters.js`, `core/tests/test_list_filters.py`
- Modify: `core/views/referee.py:41-52` (`RefereeListView`), `core/views/team.py:35-52` (`TournamentTeamListView`), `templates/referee/list.html`, `templates/team/list_all.html`, `templates/_sidebar.html` (a dot `<span class="dot">` on Teams and Referees when the key is in `nav_filtered_lists`), `templates/base.html` (load `saved_filters.js` deferred), `static/css/rcj-theme.css` (`.fbar*`, `.chip`, `.side-item .dot`, copied from `bundle-a-v4.html`)

**Interfaces:**
- Consumes `resolve_filters` / `FilterSpec` from Task 7.
- The partial takes `state` (a `FilterState`), `controls` (rendered by the page) and `count_label` (e.g. "12 of 30 referees").
- Referees spec: `league` (an id of a league in the tournament), `q` (substring of the first or last name), `status` (`active` / `inactive`).
- Teams spec: `league`, `q` (name), `country` (a code present among the tournament's teams), `inspection` (`ok`, `failed`, `missing`, `not_ok`). `inspection` counts only when the user `can_enter_results` and the selected league has an `inspection_profile`; otherwise the cleaner returns `None` and the control isn't rendered. Status comes from `soccer.inspection.team_inspection_statuses(pairs, profile_by_team)` for today's date in the tournament time zone.
- JS: `<select>` change submits the form; the name input submits 400 ms after the last keystroke; the cursor and focus are restored after reload with the `autofocus` attribute on the field that was edited. Without JS, a visible "Filter" button submits.

- [ ] **Step 1: Failing tests:**
  - `test_referee_filters_narrow_list` (league, name, status)
  - `test_team_filters_narrow_list` (league, name, country)
  - `test_inspection_filter_only_for_editors_on_inspected_soccer_league`: hidden for anon/viewer, for "All leagues" and for a rescue league; `not_ok` returns failed + missing teams.
  - `test_restored_banner_rendered`: the response contains "Showing your saved filter" and a "Clear filters" link to `?clear=1`.
  - `test_sidebar_dot`
  - `test_count_label` ("12 of 30 referees")
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement**, matching `bundle-a-v4.html`: tinted bar plus note when restored; chips with × links (a URL with that field emptied); highlighted (`.set`) controls in use; plain bar otherwise. The Teams overview keeps its grouped-by-league panels, filtered.
- [ ] **Step 4: Run** the tests, then screenshot the restored and clean states.
- [ ] **Step 5: Commit** `feat(lists): saved per-user filters on Teams and Referees (#263)`. Include the Task 7 files.

### Task 9: Finish

- [ ] **Step 1:** `uv run pytest -n auto` and `uv run ruff check . && uv run ruff format --check .`. Expected: all clean.
- [ ] **Step 2:** Run the demo script from the spec end to end on :8001 with demo data. Save screenshots of each step.
- [ ] **Step 3:** Get a Codex second opinion with `codex review --base main`. Fix the findings.
- [ ] **Step 4:** Open a PR (body: what, why, demo script, screenshots via the gh-pr-image skill, `Closes #40, #43, #263`). Then run review-anvil-improve-pr. No AI attribution.
