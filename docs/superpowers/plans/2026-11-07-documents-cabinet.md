# Documents and Cabinet Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Move documents, reviews, Cabinet, team portal and surveys out of `rescue` into a new
sport-neutral `documents` app with one set of pages (Rescue design, both feature sets), one URL
set, per-league permissions, a portal for every team, View as team, an editable type library, and
remove Rescue Reservations.

**Architecture:** Model renames happen first inside `rescue` (real, cheap table/column renames),
then a state-only move into the new app (`SeparateDatabaseAndState`), then table renames to
`documents_*`. Views/helpers move module by module with imports rewritten; the `rescue:` and
`materials:` URL duplicates collapse into `documents:`, `cabinet:`, `portal:`, `surveys:`, with
308 redirects for team-facing paths that were ever emailed or stored in rich text.

**Tech Stack:** Django 5 / Python 3.14, pytest + pytest-django (xdist), Postgres 16 (CI) /
SQLite fallback, plain JS in `static/js`.

**Spec:** `docs/superpowers/specs/2026-11-07-documents-cabinet-design.md`

## Global Constraints

- No data is copied or lost: only renames (`RenameModel`, `RenameField`, `AlterModelTable`) and
  state-only moves; Reservations are the only tables dropped.
- Every team-facing URL that exists on `origin/main` or in the stack keeps working via 308
  redirect with the token kept: `rescue/team/<team_pk>/<token>/` and its `cabinet/`,
  `cabinet/files/<pk>/`, `document/`, `document/upload-image/`, `survey/<pk>/` children, the
  `materials` portal paths, and `rescue/document-images/<key>/` (stored in rich-text answers,
  `core/richtext.py:172`).
- Staff-facing old URL names are deleted outright (stack unreleased); no aliases, no shims.
- User-facing words: **Documents**, **Cabinet**, **View as team**, **Users & roles**. The word
  "Materials" disappears from the UI.
- Banner copy (exact): `You are viewing as {team}. Anything you do here is saved for {team} and
  recorded as you.` Plus, when a gate is closed for teams: `Closed for teams since {time}.`
- Capabilities after this work: `DOCS_CONFIGURE`, `DOCS_REVIEW`, `TEAM_RESOURCES`; superuser for
  the site type library. `RESCUE_TEAM_SERVICES` no longer exists.
- Every route stays in `core/tests/test_access_matrix.py` and `core/tests/test_archive_lock.py`.
- AGENTS.md: issues #293, #295, #294 claimed; PR body uses `Closes #293`, `Closes #295`,
  `Refs #294` (interview planning remains).
- No new dependencies.

## Test command

Tests run on the host against the Docker Postgres (CI parity; avoids the Windows `strftime`
failures of the SQLite run):

```
$env:DATABASE_URL="postgres://rcj:rcj@localhost:5432/rcj"; uv run pytest -n auto -q -p no:cacheprovider <paths>
```

(`docker compose up -d db` first. pytest-django creates its own `test_rcj` database.)
Baseline before Task 1: record the full-suite failure list to `%TEMP%\baseline-failures.txt`;
"suite passes" below means "no failures beyond the baseline list".

## Review Focus

1. Old emailed portal link (`/t/<slug>/rescue/team/<pk>/<token>/document/`) after the move →
   308 to the new path with the same token, then 200. Test in Task 4.
2. Rich-text answer containing `/t/<slug>/rescue/document-images/<key>/` → image still loads.
   Test in Task 4.
3. Audit history of an existing document/portal row still shows after the move (ContentType
   rows renamed, not recreated). Test in Task 3.
4. A soccer committee member opening the Rescue Cabinet or a Rescue team's View as team → 403/404.
   Test in Task 7.
5. A team created by CSV import, CatiGoal import or `import_cms` has a portal at once, also when
   the tournament is archived later; an archived tournament's new team gets none. Test in Task 5.

---

## File Structure

New app `documents/`:

| File | Responsibility | Comes from |
|---|---|---|
| `documents/apps.py`, `__init__.py` | app config, label `documents` | new |
| `documents/models.py` | all models (portal, documents, submissions, reviews, cabinet, surveys, types) | model classes from `rescue/models.py:57` (`RescueTeamProfile`), `rescue/documents.py`, `rescue/review.py`, `rescue/cabinet.py`, `rescue/surveys.py` |
| `documents/portal.py` | portal mixin, paths, View as team, regenerate, portal-on-create signal | `rescue/portal.py` |
| `documents/submit.py` | team-facing document form, uploads, answer images | views/helpers of `rescue/documents.py` |
| `documents/hub.py` | Documents hub, document settings, delete/reset, mail texts, reviewers, hand-ins by team, award results | `rescue/materials.py` views + `rescue/documents.py` admin views |
| `documents/review.py` | review config/assignments/status/queue/form, scoring | `rescue/review.py` (non-model part) |
| `documents/cabinet.py` | Cabinet pages and team downloads | `rescue/cabinet.py` (non-model part) |
| `documents/surveys.py` | surveys | `rescue/surveys.py` (non-model part) |
| `documents/types.py` | type library (site + tournament), copy, reset | new (replaces `soccer/materials.py` catalogue) |
| `documents/submissions.py`, `conflicts.py`, `deadlines.py` | as today | `rescue/` same names |
| `documents/forms.py` | document, cabinet, review, survey, type forms | parts of `rescue/forms.py` (`:859-1219`) + `MaterialConfigForm` |
| `documents/urls.py` | four namespaces + legacy redirects | `rescue/urls.py` parts, `core/urls_materials.py` |
| `documents/templatetags/document_tags.py`, `survey_tags.py` | as today | `rescue/templatetags/` |
| `documents/migrations/` | state move, table renames, type library, portal backfill, kind migration | new |
| `templates/documents/`, `templates/cabinet/`, `templates/portal/`, `templates/surveys/` | pages | `templates/rescue/document_*`, `cabinet_*`, `portal_*`, `survey_*`, `_portal_*_card`, `_block_builder`, `_review_submission_blocks`, `my_reviews`; `templates/materials/*` |
| `documents/tests/` | tests for the above | `rescue/tests/test_{documents*,document_kinds*,handin_messages,my_reviews,review*,reviewer_roles_by_sport,step4_review_fixes,staff_role_access,cabinet*,surveys,portal,soccer_team_resources,committee_team_services,materials_*,mail_texts,community_award}.py` |

Deleted: `rescue/reservations.py`, `rescue/templatetags/reservation_tags.py`,
`core/templatetags/reservation_tags.py`, `templates/rescue/reservation_*.html`,
`templates/rescue/_portal_reservation_card.html`, `rescue/tests/test_reservations.py`,
`core/urls_materials.py`, `soccer/materials.py` catalogue + `soccer/material_templates/`,
`MaterialsSeeded`.

---

### Task 0: Baseline

- [ ] **Step 1:** `docker compose up -d db`, run the full suite with the test command, save the
  failing test ids to `%TEMP%\baseline-failures.txt` (expect 0 on Postgres; record whatever is
  there).
- [ ] **Step 2:** No commit.

### Task 1: "Users & roles" label

**Files:** `templates/_sidebar.html:71`, `templates/staff/roles.html:6`, `core/nav_sections.py:31`,
tests that assert the label (`grep -rn "Volunteer Accounts" */tests`).

- [ ] **Step 1:** Update tests that pin the sidebar/section/page label to `Users & roles` (keep
  wizard step assertions on "Volunteer Accounts").
- [ ] **Step 2:** Change the three labels. Run `core/tests/test_nav_sections.py
  core/tests/test_staff_roles.py`; PASS.
- [ ] **Step 3:** Commit `fix(nav): bring back the Users & roles label`.

### Task 2: Remove Rescue Reservations

**Files:** delete list above; modify `rescue/models.py` (~371–420 imports), `rescue/urls.py`
(6 names), `core/sports.py:101-108`, `templates/rescue/portal_home.html` (reservation card
include), `rescue/tests/factories.py:~217-256`, `rescue/tests/test_committee_team_services.py`,
`core/tests/test_access_matrix.py:500-504`, `core/tests/test_archive_lock.py:137`,
`rescue/tests/test_urls.py:165-168`, any `reservation` mention in `docs/`.
New migration `rescue/migrations/0016_remove_reservations.py`: `DeleteModel` for
`RescueReservationBooking`, `RescueReservationSlot`, `RescueReservation` (in that order).

- [ ] **Step 1:** `grep -rni reservation --include=*.py --include=*.html --include=*.js --include=*.css --include=*.md .` and delete every hit that belongs to the feature.
- [ ] **Step 2:** `uv run python manage.py makemigrations rescue --check` shows only the new
  migration; run the suite; PASS.
- [ ] **Step 3:** Commit `feat(rescue): remove reservations` (body: `Refs #294`).

### Task 3: New app, model renames and state move (no behaviour change)

**Interfaces — Produces** (model names, related names, used by every later task):

| Old | New | Related-name changes |
|---|---|---|
| `RescueTeamProfile` | `TeamPortal` | `team.rescue_profile` → `team.portal` |
| `DocumentConfig` | `Document` | `tournament.rescue_document_configs` → `tournament.documents`; `league.document_configs` → `league.documents` |
| `TeamDocument` (fields `profile`, `config`) | `Submission` (fields `portal`, `document`) | `portal.documents` → `portal.submissions`; `document.team_documents` → `document.submissions` |
| `TeamDocumentVersion` (`document`) | `SubmissionVersion` (`submission`) | |
| `DocumentFile` | `SubmissionFile` (`submission`) | |
| `DocumentAnswerImage` | `SubmissionImage` (`submission`) | |
| `DocumentReviewer` | `Reviewer` | `user.rescue_document_reviewer_grants` → `user.reviewer_grants`; `league.rescue_document_reviewers` → `league.reviewers` |
| `DocumentReview` (`document`) | `Review` (`submission`) | `reviewer.rescue_document_reviews` → `reviewer.reviews` |
| `ReviewBlock` (`config`), `ReviewQuestion`, `ReviewAssignment` | same names (`ReviewBlock.document`) | `league.rescue_review_blocks` → `league.review_blocks` |
| `CabinetFile`, `Survey`, `SurveyAnswer`, `SurveyFileAnswer` | same | |
| `MaterialsSeeded` | kept until Task 9 | |

Migrations, in order:
1. `rescue/0017_rename_document_models.py`: `RenameModel` + `RenameField` + `AlterField`
   (related names) for the table above, inside `rescue` (real renames: tables, M2M tables and
   columns follow Django's rename logic).
2. `documents/0001_initial.py`: `SeparateDatabaseAndState(state_operations=[CreateModel(...,
   options={"db_table": "rescue_<newname>"})], database_operations=[])` for every moved model,
   depends on `rescue/0017`. M2M fields get `db_table` of the existing M2M tables.
3. `rescue/0018_move_to_documents.py`: `SeparateDatabaseAndState(state_operations=[DeleteModel]
   ...)`, depends on `documents/0001`. Plus `RunPython` that renames the `django_content_type`
   rows (`app_label='rescue', model=<old lower>` → `app_label='documents', model=<new lower>`)
   so audit entries and permissions follow; reverse renames back.
4. `documents/0002_table_names.py`: `AlterModelTable` to Django defaults (`documents_<name>`)
   for every moved model (drop the explicit `db_table`).

Code moves (pure moves; imports rewritten everywhere, including `core/`, `soccer/`,
`demo` seeds under `core/management`, tests): see File Structure. `audit_register` calls and
`core/activity_tags.py:330,505,514` keys move to the new model labels. `INSTALLED_APPS` gains
`"documents"` after `"rescue"`. URL names stay as they are in this task (`rescue:`/`materials:`
point at the moved views) so the diff stays a move.

- [ ] **Step 1: Write the failing test** `documents/tests/test_move.py::test_audit_history_survives_the_move` — create a `Document` and change it, assert `LogEntry.objects.get_for_object(doc).count() == 2` and `ContentType.objects.get_for_model(Document).app_label == "documents"`; plus `test_tables_are_documents_named`: `Document._meta.db_table == "documents_document"`.
- [ ] **Step 2:** Run it; FAIL (`documents` not installed).
- [ ] **Step 3:** Create the app, migrations 1–4, move the code, rewrite imports
  (`grep -rn "rescue\.\(documents\|review\|cabinet\|portal\|surveys\|materials\|submissions\|conflicts\|deadlines\)\|RescueTeamProfile\|rescue_profile\|DocumentConfig\|TeamDocument\|DocumentReview\|DocumentFile\|DocumentAnswerImage"` must end empty outside migrations).
- [ ] **Step 4:** `makemigrations --check` clean; `migrate` forward and `migrate documents zero`
  + `migrate rescue 0016` backward on a scratch DB both succeed; full suite PASS.
- [ ] **Step 5:** Commit `refactor: move documents, cabinet, portal and surveys into their own app`.

### Task 4: One URL set and legacy redirects

**Interfaces — Produces:** namespaces `documents:`, `cabinet:`, `portal:`, `surveys:` mounted
under `/t/<slug>/`. Names (one per page; duplicates collapse):

- `portal:home`, `portal:calendar`, `portal:document`, `portal:document_upload_image`,
  `portal:cabinet`, `portal:cabinet_file`, `portal:survey`, `portal:regenerate`,
  paths `team/<int:team_pk>/<str:token>/...`; `documents:answer_image` at `documents/images/<str:key>/`.
- `documents:hub`, `documents:submissions`, `documents:settings`, `documents:settings_wide`,
  `documents:files`, `documents:files_wide`, `documents:delete`, `documents:delete_wide`,
  `documents:reset`, `documents:results`, `documents:import_teams`, `documents:mail_texts`,
  `documents:reviewers`, `documents:teams`, `documents:my_reviews`, `documents:review_config`,
  `documents:review_assignments`, `documents:review_status`, `documents:review_queue`,
  `documents:review_team`, `documents:review_file`.
- `cabinet:browse`, `cabinet:everyone`, `cabinet:sport`, `cabinet:league`, `cabinet:team`, `cabinet:file`.
- `surveys:list`, `surveys:edit`, `surveys:answers`, `surveys:answer_file`.
- Hub, browse and survey list take `?sport=<league_type>` (Task 7 uses it).

Legacy redirects (`documents/urls.py`, a `LegacyRedirect(RedirectView)` with `permanent=True`,
308 via `HttpResponsePermanentRedirect` subclass preserving method and query): every
team-facing path listed in Global Constraints, from both `rescue/` and `materials/` prefixes.
Delete `core/urls_materials.py`, the moved entries of `rescue/urls.py`, the
`templates/materials/` + `templates/rescue/` copies (one template per page, in the Rescue
design; moved to `templates/documents|cabinet|portal|surveys/`). `rescue/templatetags` keeps
only Rescue-run tags.

- [ ] **Step 1: Failing tests** `documents/tests/test_legacy_urls.py`:
  `test_old_portal_document_link_redirects_with_token` (GET `/t/<slug>/rescue/team/<pk>/<tok>/document/` → 308, `Location` ends `/t/<slug>/team/<pk>/<tok>/document/`, follow → 200);
  same for `materials` portal home, `cabinet/files/<pk>/`, `survey/<pk>/`;
  `test_old_answer_image_url_still_serves` (`/t/<slug>/rescue/document-images/<key>/` → 308 → 200 image bytes).
- [ ] **Step 2:** FAIL.
- [ ] **Step 3:** New `documents/urls.py`; rewrite every `reverse`/`{% url %}`/JS string
  (`grep -rn "rescue:\(document\|team_portal\|team_document\|team_cabinet\|cabinet\|survey\|team_survey\|my_reviews\|document_answer_image\)\|materials:"` ends empty); update
  `core/richtext.py:172`, `core/sports.py`, `core/wizard.py:140-148`, `core/nav_sections.py`,
  `core/context_processors.py:190-193`, access and archive matrices, `rescue/tests/test_urls.py`.
  Merge duplicate tests that only differed by namespace.
- [ ] **Step 4:** Tests PASS; full suite PASS.
- [ ] **Step 5:** Commit `refactor(documents): one URL set, redirects for team links`.

### Task 5: A portal for every team

**Interfaces — Produces:** `documents.portal.ensure_portal(team) -> TeamPortal | None` (None when
the tournament is archived); `post_save` receiver on `core.Team` (created only) calling it;
`TeamPortal.objects` always present for live tournaments.

Migration `documents/0003_portal_for_every_team.py`: `RunPython` creating a portal (random token,
`secrets.token_urlsafe(32)` as today) for every team without one whose tournament is not
archived. Delete `TeamPortalCreateView`, `SoccerTeamPortalCreateView`, their URLs, the
`can_create`/`create_url` branch of `core/templatetags/team_tags.py`, the form in
`templates/team/_portal_actions.html:10-11`, and the lazy `get_or_create_team_profile` fallbacks
(callers use `team.portal`; account mode still creates when missing only if not archived).

- [ ] **Step 1: Failing tests** `documents/tests/test_portal_every_team.py`:
  `test_team_created_by_form_has_portal`, `test_team_from_csv_import_has_portal`,
  `test_team_from_import_cms_has_portal`, `test_archived_tournament_team_gets_none`,
  `test_migration_backfills_live_teams_only` (MigrateTestCase pattern used in repo:
  `transaction=True`, `MigrationExecutor`).
- [ ] **Step 2:** FAIL. **Step 3:** implement. **Step 4:** PASS + suite.
- [ ] **Step 5:** Commit `feat(portal): every team has a portal link` (body `Refs #295`).

### Task 6: View as team

**Interfaces — Consumes:** `TeamPortalMixin` (moved). **Produces:** `self.viewing_as_staff:
bool` on the mixin (account mode, user not a contact of the team); context `view_as_team`
(`{"team", "back_url", "closed_since": datetime | None}`); template
`templates/portal/_view_as_banner.html` included by every portal page.

Rules:
- Who: host, superuser, or `can(user, tournament, cap, league=team.league)` for `TEAM_RESOURCES`
  or `DOCS_CONFIGURE`. Reviewers alone: 404 (as today for non-staff).
- Button label `View as team` (was `Open as host`) in `templates/team/_portal_actions.html`;
  `back_url` = the referring staff page (`?back=` param, validated with
  `url_has_allowed_host_and_scheme`), default the team page.
- Writes allowed; existing staff bypass of deadline, disabled and closed-survey gates kept;
  submissions after the deadline still get `late=True` by clock, penalties as for teams.
- Every portal write while `viewing_as_staff` runs inside `audit_context(additional_data={"source": "portal", "team": team.pk, "as_team": True})`, actor = request.user.
- Contact of the team: no banner. Signed-in user on a token link: no banner.

- [ ] **Step 1: Failing tests** `documents/tests/test_view_as_team.py`:
  `test_host_sees_banner_with_exact_copy`, `test_contact_sees_no_banner`,
  `test_token_link_shows_no_banner_for_signed_in_host`,
  `test_host_upload_is_audited_as_host_for_team` (LogEntry actor == host, additional_data
  `as_team` True, `team` == pk), `test_host_late_submission_is_marked_late`,
  `test_closed_banner_line_after_deadline`, `test_reviewer_only_cannot_view_as_team` (404),
  `test_soccer_committee_cannot_view_rescue_team` (404).
- [ ] **Step 2–4:** FAIL → implement → PASS + suite.
- [ ] **Step 5:** Commit `feat(portal): view as team`.

### Task 7: Permissions and sidebar

**Files:** `core/roles.py` (drop `RESCUE_TEAM_SERVICES` and its label; committee cap sets keep
the rest), `core/sports.py` (sport Tools: `Documents` → `documents:hub?sport=<key>`, `Cabinet` →
`cabinet:browse?sport=<key>`, `Surveys` → `surveys:list?sport=<key>`; caps `DOCS_CONFIGURE`,
`TEAM_RESOURCES`, `TEAM_RESOURCES`), `templates/_sidebar.html` (tournament section: `Documents`,
`Cabinet` when `nav_is_host` or superuser), `core/nav_sections.py`, `documents/portal.py`
(`TeamServicesRequiredMixin` deleted), `core/templatetags/team_tags.py:48` (cap
`TEAM_RESOURCES`), access matrix rows.

Interfaces — Produces: `documents.scope.leagues_for(user, tournament, cap, sport=None) ->
QuerySet[League]` — host/superuser: all (of `sport` if given); else leagues where `can(...)`.
Hub, Cabinet browse, survey list, hand-ins, reviewers and team tables filter with it; wide
(Everyone / sport) items and folders keep today's edit rule.

- [ ] **Step 1: Failing tests** `documents/tests/test_scope_and_sidebar.py`:
  `test_host_sidebar_has_tournament_documents_and_cabinet`,
  `test_committee_sidebar_has_no_tournament_entries`,
  `test_rescue_committee_sees_only_rescue_entries_and_leagues` (sidebar + hub rows),
  `test_soccer_committee_gets_403_on_rescue_cabinet_league`,
  `test_sport_filter_limits_hub_to_sport`,
  `test_user_without_caps_sees_no_documents_entries`.
- [ ] **Step 2–4:** FAIL → implement → PASS + suite (`makemigrations --check` clean;
  role caps are code, no migration).
- [ ] **Step 5:** Commit `feat(documents): per-league access and sidebar entries` (body `Closes #295`).

### Task 8: One hub in the Rescue design; Rescue documents become ordinary documents

**Files:** `documents/hub.py`, `templates/documents/hub.html` (base: `rescue/document_admin.html`
cards; each card lists its documents as rows with the #529 columns), `templates/documents/teams.html`
(per-document team table from `rescue/document_teams.html`), tabs from `materials/_tabs.html`
restyled; `documents/models.py` (`Document.Kind` removed after migration), `documents/review.py`
(`_KIND` ContextVar, `_is_document`, `config_filter` removed; document id carried in URL kwarg),
`documents/submit.py`, `rescue/ranking.py:73-76`.

Migration `documents/0004_documents_are_items.py`: for `kind="document"` rows set
`requirement = "required" if enabled else "off"`, `counts_toward_ranking = True`, keep name;
then `RemoveField kind`. Reverse: set kind back for rows of rescue leagues created before.

Weights: `Document.ranking_weight` DecimalField(5,2, null) — percent of the league's document
score; required and summing to 100.00 (±0.01) over the league's documents with
`counts_toward_ranking=True`, validated by `documents.scoring.validate_weights(league) ->
list[str]` (errors) and shown on the hub ("Weights: 100% ✓" / "add up to 87%, must be 100%";
saving a weight set that breaks the sum is refused with that message). League setting
`documents_points` on the Soccer award config (Decimal, default = old sum of `ranking_points`).
`documents.scoring.league_document_score(league) -> dict[team_id, Decimal]` = Σ weight/100 ×
normalized score (0–100) of counting documents; a team missing a score gets 0 for that document
(as today's absolute mode). `rescue/ranking.py` uses it for its 20% part; `soccer/award_ranking.py`
uses `documents_points × score / 100` in place of the per-material absolute scores (columns per
document still shown). Migration: Soccer documents get weight = points / Σpoints × 100 (rounded,
last one absorbs the rounding) and `documents_points` = Σpoints; migrated Rescue document 100.00.
`ranking_points` is then removed.

Remove: `_require_rescue_league`, the Rescue-only hub view, `.exclude(kind=DOCUMENT)` filters,
"Use the standard items" (view, URL, button, `ensure_soccer_materials`/`use_standard_items`),
`MaterialsSeeded` (model + migration `RemoveModel`).

- [ ] **Step 1: Failing tests** `documents/tests/test_unified_hub.py`:
  `test_rescue_league_card_lists_its_documents_and_add_document`,
  `test_rescue_league_can_have_two_documents_with_own_deadlines`,
  `test_no_use_standard_items_button`,
  `test_migrated_enabled_rescue_document_is_required_and_counts`,
  `test_migrated_disabled_rescue_document_is_off`,
  `test_ranking_with_one_counting_document_matches_old_value` (fixture scores 80 → same blended
  rank as the pre-change `compute_document_scores` result recorded in the test),
  `test_ranking_weights_two_documents` (weights 70/30, normalized 80 and 60 → 74),
  `test_weights_must_add_up_to_100` (60/30 refused with "add up to 90%, must be 100%"),
  `test_soccer_award_totals_unchanged_after_weight_migration` (TDP/poster/video scores before
  and after migration give the same totals),
  `test_rescue_document_settings_offer_attach_from_cabinet` (settings page of a Rescue
  document renders the Cabinet picker URL).
- [ ] **Step 2–4:** FAIL → implement → PASS + suite. Smoke in Docker demo: Rescue league hub,
  add a second document, team portal shows two cards.
- [ ] **Step 5:** Commit `feat(documents): every league has documents, one hub`.

### Task 9: Document type library

**Interfaces — Produces:** model `DocumentType` (fields: `name`, `description`, `hand_in`,
`formats`, `max_file_mb`, `blocks` JSON, `requirement`, `counts_toward_ranking`,
`unscored`, `scope`, `rubric` JSON, `score_mode`, `late_policy`, `late_penalty_percent`,
`deadline_zone`, `sport` (blank = any), `year`, `tournament` FK null = site, `source` FK self
null); `Document.type` FK null (`on_delete=SET_NULL`).
`documents.types.copy_to_tournament(site_types, tournament) -> list[DocumentType]`;
`documents.types.add_document(league, type=None, name=None) -> Document`;
`documents.types.reset_to_type(document) -> None`. Pages: `documents:types` (site library,
superuser), `documents:tournament_types` (host/`DOCS_CONFIGURE`: list, edit copies, "Copy from
library"), "Add document" form offering tournament types + empty. Editing a type never touches
documents.

Migration `documents/0005_document_types.py`: create model; seed site types (year 2026) from
`CATALOGUE` + `material_templates/2026/*.json` (values copied into the migration, not imported);
for each tournament with documents whose `template_key` is set, copy the matching site types
and link `Document.type`; then `RemoveField template_key`. Delete `soccer/materials.py`
catalogue code and `soccer/material_templates/`. No standard flag, nothing copied automatically.

- [ ] **Step 1: Failing tests** `documents/tests/test_types.py`:
  `test_site_library_seeded_with_five_soccer_types`,
  `test_only_superuser_edits_site_library` (host 403),
  `test_copy_from_library_creates_editable_tournament_copies`,
  `test_add_document_from_type_copies_settings_and_rubric`,
  `test_editing_type_leaves_documents_unchanged`,
  `test_reset_to_type_restores_settings`,
  `test_existing_soccer_document_linked_to_tournament_copy_after_migration`,
  `test_new_league_gets_no_documents_or_types_by_itself`.
- [ ] **Step 2–4:** FAIL → implement → PASS + suite.
- [ ] **Step 5:** Commit `feat(documents): editable document type library` (body `Closes #293`).

### Task 10: No missing-hand-in to-dos

**Files:** `soccer/todo.py:85` (`_item_rows` missing-hand-in rows only), `documents/hub.py`
(`TODO_GROUPS`, `materials_todo` and the hub panel), keep `missing_items_by_team` (used by the
"Still has to hand in" mail filter, `core/mail_recipients.py:151`); tests
`test_materials_todo.py` (delete), `test_materials_scope.py`, `test_materials_deadlines.py`.

- [ ] **Step 1: Failing tests:** `test_missing_hand_in_is_not_a_todo` (league with a required
  document, team without submission → no to-do item mentions it; host dashboard panel absent),
  `test_still_has_to_hand_in_filter_lists_team` (mail recipients filter still returns the team).
- [ ] **Step 2–4:** FAIL → implement → PASS + suite.
- [ ] **Step 5:** Commit `feat(documents): missing hand-ins only in the mail filter`.

### Task 11: Docs, cleanup, verification

- [ ] Update `docs/visibility-matrix.md`, `docs/DESIGN.md` mentions, README feature list,
  `docs/superpowers/specs/2026-10-22-team-contacts-portals-design.md` note "superseded by
  2026-11-07".
- [ ] `uv run ruff check . && uv run ruff format --check .`; full suite against Postgres; compare
  with baseline.
- [ ] Docker demo smoke: rebuild `web`, `migrate` on `rcj_pr533` copy, run
  `..\seed_rescue_pr533.py`, then as host: sidebar entries, Rescue hub with 2 documents, View as
  team banner + upload, old `/rescue/team/<pk>/<tok>/` link redirects, Cabinet sport filter; as a
  soccer committee user: no Rescue entries.
- [ ] Commit; push branch; open draft PR on top of `pr/2026-11-publishing` with `Closes #293`,
  `Closes #295`, `Refs #294`.
