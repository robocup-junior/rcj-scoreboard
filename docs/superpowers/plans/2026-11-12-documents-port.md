# Documents port onto main: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace main's documents/materials/Cabinet/portal/review/survey code with the `documents` app from branch `feat/documents-cabinet-main`, adapted to main and to the 2026-11-12 decisions.

**Architecture:** Copy the reference app from `../rcj-ref-cabinet-main/documents` (read-only worktree of 9d13ac7c; behaviour reference = its spec `docs/superpowers/specs/2026-11-08-documents-cabinet-on-main.md` Part B) into `documents/`, strip what the design removes, wire it to main's core helpers, then rewire every main feature that used the old code. Old tables are dropped; no data is copied.

**Tech Stack:** Django 6, PostgreSQL, pytest (`--reuse-db`, `filterwarnings=error`), ruff, Playwright browser tests, vanilla JS.

**Spec:** `docs/superpowers/specs/2026-11-12-documents-port-design.md` (wins over the reference spec).

## Global Constraints

- Reference code: `C:/Users/stefa/Documents/RoboCup/rcj-ref-cabinet-main` (read-only; never edit). Earlier variant for comparison only: `../rcj-ref-pr534`.
- Delete the stale untracked `documents/` dir (only `__pycache__`) before creating the app.
- Main's shared helpers win: `core/widgets.py` (`PickList`, `PickGroup`), `core/picklists.py`, `core/saved_filters.py`, `core/affiliation.py` (DB `Region`), `static/js/{picklist,confirm_forms,copy_link,auto-submit,saved_filters}.js`. Extend them; never add a parallel module.
- A document has exactly one league (`Document.league` non-null). No `Document.sport`, no `shared_key`, no wide routes/pills.
- No `TeamPortal` model and no portal token anywhere; `Team.portal_token` is removed. Portal URLs: `/t/<slug>/team/<team_pk>/…`.
- Template audience field: `DocumentType.audience` = `""` (Everyone) or a `League.Type` value; label "For".
- Wording as the reference spec §A3.9 (Save / Add / Create / Delete / Remove / Cancel; "message", never "mail" for a message; roles page "Users & roles").
- Every new route is listed in `core/tests/test_access_matrix.py` and `tests/test_urls.py`.
- Archive lock (`core.archive.locks_tournament` / `lock_tournament`) guards every new POST that writes tournament data.
- Commit after each task; `git push` after each task (user: push regularly).
- Checks per task: `uv run pytest <task tests> -q`, `uv run ruff check . && uv run ruff format --check .`. Test DB: `DATABASE_URL=postgres://rcj:rcj@localhost:5432/rcj` with the `rcj-test` db container up; after migration changes run once with `--create-db`.

## Review Focus

1. A committee user of one sport opening another sport's document, template, Cabinet folder or Ranking card → 404/403, never data (Task 3, 6, 7 tests).
2. A reviewer with a conflict of interest reaching a team's files through a direct URL → 403 (Task 5 test `test_conflicted_reviewer_file_url_is_refused`).
3. Archived tournament: every document/Cabinet/review POST refused (Task 9 test `test_archived_tournament_refuses_document_writes`).
4. A league with weights not summing to 100 on the Ranking tab → totals still shown, plus the hub's weight problem text, no crash (Task 8 test `test_ranking_with_bad_weights_shows_problem`).
5. Team contact signed in for team A opening team B's portal/document URL → 404 (Task 7 test `test_contact_cannot_open_other_team_portal`).

---

### Task 1: Data layer cutover

**Files:**
- Create: `documents/{__init__,apps,models,scoring,conflicts,deadlines,scope}.py`, `documents/migrations/0001_initial.py`, `documents/library/rcj-templates.json`
- Create: `rescue/migrations/00NN_drop_documents.py`, `core/migrations/00NN_drop_portal_token_and_materials_conflicts.py`
- Delete: `rescue/{documents,materials,cabinet,surveys,review,portal,submissions,reservations}.py`, `soccer/materials.py`, `soccer/material_templates/`, `core/urls_materials.py`, `templates/materials/`, the document/cabinet/survey/reservation/review/portal templates under `templates/rescue/`, `rescue/templatetags/{document_tags,survey_tags,reservation_tags}.py`, `static/js/rescue_{document_builder,review_builder,team_access_filter}.js`, and every test that only covers deleted code. Before deleting `rescue/deadlines.py`, `rescue/conflicts.py`, `rescue/forms.py`: keep any non-document symbol (grep importers).
- Modify: `rcj_scoreboard/settings.py` (add `"documents"`), `rcj_scoreboard/urls.py`, `rescue/urls.py`, `rescue/models.py` (drop `RescueTeamProfile` if unused), `core/models.py` (drop `Team.portal_token`, its audit exclusion, `Tournament.materials_conflicts_off`), and minimal rewires so the project imports: `core/builtin_roles.py` (→ `documents.models.sync_reviewer_rows`), `rescue/ranking.py` (→ `documents.scoring.league_document_score(league)[team]/100`), `core/richtext.py` (`ANSWER_IMAGE_URL_NAME = "documents:answer_image"`), `core/activity_tags.py` (model labels → `documents.*`; drop "link issued"), `core/mail_recipients.py`, `core/mail_views.py`, `core/templatetags/team_tags.py`, `core/notifications/outbox.py`, `soccer/award_ranking.py`, `soccer/todo.py`, `rescue/todo.py`, `core/wizard.py`, `core/sports.py`, `core/nav_sections.py`, `core/context_processors.py` (remove dead links now; Tasks 3–10 add the new ones).
- Test: `documents/tests/test_models.py`, `documents/tests/test_scoring.py`, `documents/tests/factories.py`, `documents/tests/conftest.py`

**Interfaces:**
- Produces models (from reference `documents/models.py`, adapted): `CabinetFile(tournament, league?, team?, sport, file, original_name, content_type, size, uploaded_by, created_at)`; `Document(tournament, league [required], name, description, linked_files, type?, requirement, hand_in, file_formats, max_file_mb, default_deadline, deadline_zone, late_policy, late_penalty_percent, counts_toward_ranking, score_mode, ranking_weight, scoring, order, max_length, blocks)` with `Document.objects.on()`, `is_on`, `is_unscored`; `DocumentType(tournament?, source?, name, description, hand_in, formats, max_file_mb, blocks, requirement, counts_toward_ranking, unscored, audience, rubric, scoring, score_mode, late_policy, late_penalty_percent, deadline_zone, year)`; `Submission(team, document, enabled, public, deadline, penalty_percent, answers, submitted_at, late)` unique (team, document); `SubmissionVersion`, `SubmissionFile`, `SubmissionImage`; `Reviewer(user, league)`; `DocumentSettings(tournament 1:1, conflicts_off)`; `Review`, `ReviewBlock`, `ReviewQuestion`, `ReviewAssignment`; `Survey`, `SurveyAnswer`, `SurveyFileAnswer` (moved unchanged); `sync_reviewer_rows(tournament, *, revoked=None)`; `items_for_team(team, on=False)` (league documents only); `validate_blocks_shape`.
- Produces `documents.scoring`: `counting_documents(league)`, `effective_weights(league)`, `weight_problems(league) -> list[str]`, `compute_document_scores(document) -> {team_id: entry}`, `league_document_score(league) -> {team_id: Decimal 0..100}`, `document_max_points(document)`.
- Produces `documents.conflicts`: `RULES`, `conflict_reasons(user, league, teams) -> {team_id: [str]}`, `is_conflicted(...)`.
- Audit registration as reference bottom of `models.py`, minus `TeamPortal`.

- [ ] **Step 1:** Write `documents/tests/test_models.py`: `test_document_requires_league` (save without league → `IntegrityError`), `test_document_name_unique_per_league`, `test_template_audience_everyone_or_sport` (`full_clean` refuses `audience="chess"`), `test_submission_unique_per_team_and_document`, `test_cabinet_file_one_folder` (league+team together → `ValidationError`). `documents/tests/test_scoring.py`: port reference `test_documents_decisions.py` weight/score cases (lone counting doc = 100; weights 60/40 → total = 0.6·a+0.4·b; unscored excluded; trimmed mean with 5 ratings drops high/low).
- [ ] **Step 2:** Run `uv run pytest documents/tests -q` → FAIL (app missing).
- [ ] **Step 3:** Create the app files from the reference with the removals in Global Constraints; regenerate migrations (`makemigrations documents rescue core`), write the rescue drop migration (DeleteModel for every old document/cabinet/survey/review/reservation model) and core field removals. Rewrite `rcj-templates.json` to `audience` (merge in main's `soccer/material_templates/2026/*.json` content where newer). Do the minimal importer rewires listed above; delete old code and its tests.
- [ ] **Step 4:** `uv run pytest --create-db -q -x -p no:randomly documents core/tests/test_health.py` → PASS; `uv run python manage.py check` → no errors; `uv run python manage.py makemigrations --check` → no changes.
- [ ] **Step 5:** Commit `feat(documents): data layer of the documents app; drop the old Rescue document tables` and push.

### Task 2: Shared UI pieces and OnStage/volunteer fields

**Files:**
- Create: `static/js/{tab_swap,select_rows,editor_tabs,deadline_local,document_builder,document_hub,review_builder,review_autosave,cabinet_picker,team_import,team_access_filter}.js` from reference; `templates/_league_filter.html` if main lacks it.
- Modify: `core/saved_filters.py` (add `sport_key(base, sport)`, `count_label(...)`, and only the arguments the documents pages need, keeping current callers), `core/roles.py` (`Sport.ONSTAGE`; roles `onstage.committee`, `onstage.judge`, `onstage.reviewer`; `REVIEWER_ROLES[Sport.ONSTAGE]`), `core/models_volunteer.py` (+ `preferred_roles` JSON list validated by `validate_preferred_roles`, `review_time` PositiveSmallInt 1–5 null), volunteer form/template, `docs/DESIGN.md` § Filters and tables + `AGENTS.md` line (reference commit `4baf53ee`) if main lacks them.
- Test: `core/tests/test_saved_filters.py` (extend), `core/tests/test_onstage_roles.py`, `core/tests/test_volunteer_review_fields.py` (port reference)

**Interfaces:**
- Produces: `core.saved_filters.sport_key(base: str, sport: str | None) -> str`; roles keys `"onstage.committee"`, `"onstage.judge"`, `"onstage.reviewer"`; `Volunteer.preferred_roles: list[str]`, `Volunteer.review_time: int | None`.

- [ ] **Step 1:** Tests: `test_sport_key_appends_sport` (`sport_key("documents_status","rescue") == "documents_status:rescue"`, `None` → base); `test_onstage_committee_holds_docs_configure_in_onstage_league_only`; `test_review_time_outside_1_to_5_is_refused`; `test_preferred_roles_unknown_value_is_refused`.
- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implement; migration for volunteer fields.
- [ ] **Step 4:** Run → PASS; ruff clean.
- [ ] **Step 5:** Commit `feat: OnStage roles, volunteer review fields and shared filter/table scripts`; push.

### Task 3: Documents hub, editor, templates library

**Files:**
- Create: `documents/{hub,items,types,type_views,tabs,forms,urls,context_processors}.py`, `documents/templatetags/document_tags.py`, `templates/documents/{hub,settings,types,type_edit,type_update,reset,delete,teams,results,_tabs,_unlinked_button}.html` (adapt from reference; drop wide/shared UI, Review status links)
- Modify: `rcj_scoreboard/urls.py` (mount `documents:` under `/t/<slug>/` and site `document-types/`), `core/sports.py`, `core/nav_sections.py`, `templates/_sidebar.html` (Documents entries, site menu "Document templates")
- Test: port reference `test_add_document.py`, `test_documents_setup.py`, `test_documents_deadlines.py`, `test_documents_description.py`, `test_documents_view.py`, `test_document_kinds.py`, `test_scope_and_sidebar.py`, `test_community_award.py` (choice question + results + import teams only) into `documents/tests/`, minus wide/shared/created-together cases.

**Interfaces:**
- Consumes: Task 1 models, Task 2 JS/filters.
- Produces routes: `documents:hub`, `documents:settings`, `documents:files`, `documents:delete`, `documents:reset`, `documents:teams`, `documents:results`, `documents:import_teams`, `documents:answer_image`, `documents:tournament_types`, `documents:tournament_type_edit`, `documents:tournament_type_update`, `documents:types`, `documents:types_export`, `documents:type_edit`. `documents.types.templates_for_league(league) -> QuerySet[DocumentType]` (tournament templates with `audience in ("", league.league_type)`).

- [ ] **Step 1:** Additional tests for the new rules: `test_add_document_offers_everyone_and_own_sport_templates_only` (league RL sees templates with audience `""` and `"rescue"`, not `"soccer"`); `test_committee_cannot_edit_other_sport_template` (403/404); `test_hub_league_cards_are_collapsible` (each league in a `<details class="doc-card">`); `test_no_created_together_choice` (`"These leagues"` not in editor HTML); `test_team_access_keeps_enabled_and_public_columns`.
- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Port views/templates/forms; template form field "For" (`audience`, choices Everyone + sports).
- [ ] **Step 4:** Run ported + new tests → PASS.
- [ ] **Step 5:** Commit `feat(documents): hub, document editor and template library`; push.

### Task 4: Status and Reviewers (assignment, auto-assign, conflict rules)

**Files:**
- Create: `documents/submissions.py`, `documents/auto_assign.py`, reviewers view (reference `hub.py` `ReviewersView` or split file), `templates/documents/{submissions,reviewers,_auto_assign_preview}.html`
- Test: port `test_documents_submissions.py`, `test_auto_assign.py`, `test_auto_assign_review.py`, `test_review_assignment_status.py`, `test_reviewer_roles_by_sport.py`, conflict-rule tests.

**Interfaces:**
- Produces: `documents:submissions`, `documents:reviewers`; `documents.submissions.submission_rows(tournament, leagues, filters) -> list[Row]`; `documents.submissions.pending_reviewers(tournament, leagues, document=None) -> dict[User, list[(team, document)]]` (used by Task 10).

- [ ] **Step 1:** Tests: ported, plus `test_status_filter_saved_per_sport`, `test_pending_reviewers_lists_only_unfinished` (reviewer A submitted all, B has one draft → only B).
- [ ] **Step 2:** Run → FAIL. **Step 3:** Port. **Step 4:** PASS.
- [ ] **Step 5:** Commit `feat(documents): Status and Reviewers tabs with auto-assign`; push.

### Task 5: Review queue, review form, My reviews

**Files:**
- Create: `documents/review.py` (without `ReviewStatusView` and its route), `templates/documents/{review_queue,review_form,my_reviews}.html`
- Test: port `test_documents_review.py`, `test_review.py`, `test_my_reviews.py`, `test_review_config_roster.py`, `test_step4_review_fixes.py`

**Interfaces:**
- Produces: `documents:review_queue`, `documents:review_team`, `documents:review_file`, `documents:review_config`, `documents:my_reviews`; context processor flag for sidebar "My reviews".

- [ ] **Step 1:** Ported tests + `test_conflicted_reviewer_file_url_is_refused` (403 with "You have a conflict of interest with this team") + `test_review_status_route_is_gone` (`NoReverseMatch` for `documents:review_status`).
- [ ] **Step 2–4:** FAIL → port → PASS.
- [ ] **Step 5:** Commit `feat(documents): review queue, side-by-side review form and My reviews`; push.

### Task 6: Cabinet

**Files:**
- Create: `documents/cabinet.py`, `templates/cabinet/*` (from reference; team folder without portal-link/regenerate block, keep View as team)
- Modify: sidebar/`core/sports.py` Cabinet entries
- Test: port `test_cabinet.py`, `test_cabinet_scope.py`, `test_sport_team_services.py`

**Interfaces:** Produces `cabinet:browse`, `cabinet:everyone`, `cabinet:sport`, `cabinet:league`, `cabinet:team`, `cabinet:file`.

- [ ] **Step 1:** Ported tests + `test_team_folder_has_no_portal_link_text` + `test_soccer_committee_cannot_open_rescue_sport_folder` (403).
- [ ] **Step 2–4:** FAIL → port → PASS.
- [ ] **Step 5:** Commit `feat(cabinet): Everyone, sport, league and team folders`; push.

### Task 7: Team portal without tokens, View as team, surveys

**Files:**
- Create: `documents/{portal,submit,surveys}.py`, `documents/templatetags/survey_tags.py`, `templates/portal/*`, `templates/surveys/*`
- Modify: main's portal home (schedule/calendar stays) to list document and survey cards; main's contact sign-in views/URLs (`core/team_contacts.py` `linked_teams`, the portal sign-in route) so the portal URL `/t/<slug>/team/<team_pk>/` requires a contact signed in for that team, or staff via View as team; `core/templatetags/team_tags.py` (actions: View as team only)
- Test: port `test_documents_portal.py`, `test_portal.py`, `test_surveys.py`, `test_staff_role_access.py` (View as team parts)

**Interfaces:**
- Produces: `portal:home`, `portal:document`, `portal:document_upload_image`, `portal:cabinet`, `portal:cabinet_file`, `portal:survey`; `documents.portal.portal_url(team) -> str` (absolute path, no token); `documents.portal.can_view_as_team(user, team) -> bool`; `surveys:list|edit|answers|answer_file`.

- [ ] **Step 1:** Tests: `test_anonymous_portal_visit_redirects_to_contact_sign_in` (302 to sign-in with `next`), `test_contact_cannot_open_other_team_portal` (404), `test_view_as_team_banner_and_audit_actor` (banner text verbatim from reference §2.9; audit `additional_data["as_team"] is True`, actor = staff), `test_reviewer_alone_cannot_view_as_team` (403/404), `test_portal_home_keeps_schedule`, ported survey tests.
- [ ] **Step 2–4:** FAIL → port → PASS.
- [ ] **Step 5:** Commit `feat(portal): documents and surveys on the signed-in team portal, View as team`; push.

### Task 8: Ranking tab

**Files:**
- Create: `documents/ranking_view.py` (`DocumentRankingView`), `templates/documents/ranking.html`
- Modify: `documents/tabs.py` (tabs Documents · Status · Reviewers · Ranking · Templates), `documents/urls.py`, `core/sports.py` filter keys (`documents_ranking`)
- Test: `documents/tests/test_ranking_tab.py`

**Interfaces:**
- Consumes: `documents.scoring.compute_document_scores`, `league_document_score`, `counting_documents`, `weight_problems`.
- Produces: `documents:ranking` at `/t/<slug>/documents/ranking/`, cap `DOCS_CONFIGURE`, leagues filtered by `leagues_with`.

- [ ] **Step 1:** Tests: `test_ranking_rows_sorted_by_total` (two docs 50/50, team A 80%/60% → 70.00 first, team B 40/40 → 40.00), `test_review_only_documents_have_no_column`, `test_no_weight_column` (`"Weight"` not in table header), `test_team_without_reviews_shows_zero_not_reviewed`, `test_league_without_counting_document_message` ("No document counts toward the ranking in this league."), `test_ranking_with_bad_weights_shows_problem` ("Weights add up to 70%, must be 100%."), `test_ranking_filter_league_and_team_saved`, `test_committee_sees_only_own_sport_cards`.
- [ ] **Step 2:** FAIL. **Step 3:** Implement: saved filter bar (League pick list, Team search), one card per league, columns Team / each counting document (normalized %) / Total. **Step 4:** PASS.
- [ ] **Step 5:** Commit `feat(documents): Ranking tab with interim document totals`; push.

### Task 9: Rewire kept main features

**Files:**
- Modify: `soccer/award_ranking.py` (document points from `documents.scoring`), `soccer/views/award_ranking.py`; `core/wizard.py` hand-in step → `documents:hub`; `soccer/todo.py`, `rescue/todo.py` (rubric-missing, no-deadline, no-reviewers items from `documents`; delete "hand-in link not sent"); archive lock decorators on every documents/cabinet/review/portal/survey POST view; `core/notifications/outbox.py` portal link → `documents.portal.portal_url`; conflict switch form reads/writes `DocumentSettings.conflicts_off`.
- Test: `soccer/tests/test_award_ranking.py` (rewrite fixtures to `documents`), `core/tests/test_todo.py`, `core/tests/test_wizard*.py`, `core/tests/test_archive_lock.py` (+ documents routes), notifications tests.

- [ ] **Step 1:** Tests: `test_award_ranking_reads_document_points` (soccer league, counting TDP scored 7/7 → award row includes it), `test_todo_lists_document_without_rubric`, `test_todo_has_no_handin_link_item`, `test_wizard_handin_step_links_documents_hub`, `test_archived_tournament_refuses_document_writes` (parametrized over every new POST route → 423 per main's convention), `test_notification_portal_link_has_no_token`.
- [ ] **Step 2–4:** FAIL → rewire → PASS.
- [ ] **Step 5:** Commit `refactor: award ranking, wizard, to-do, archive lock and notifications use documents`; push.

### Task 10: Messages: reminders on, hand-in link off

**Files:**
- Modify: `core/mail_models.py` (remove `HANDIN_LINK` kind/purpose; keep `HANDIN_REMINDER`), migration; `core/mail_texts.py` (drop link default); `core/mail_recipients.py` (missing-hand-in filter from `documents.submissions`); `core/mail_views.py` (compose prefill: `?purpose=handin_reminder&teams=<pk,…>` and `?reviewers=<user pk,…>`; deadline text from `documents.deadlines`); hub league card "Send a reminder", Status "Message the selected teams" and new Status button "Remind reviewers" (replace `_unlinked_button.html` uses; delete the partial).
- Test: `core/tests/test_mail*.py` (update), `documents/tests/test_messages.py`

**Interfaces:** Consumes `documents.submissions.pending_reviewers` (Task 4).

- [ ] **Step 1:** Tests: `test_send_reminder_prefills_missing_teams` (league with A missing, B handed in → compose has A only, purpose reminder), `test_message_selected_teams_prefills_ticked`, `test_remind_reviewers_follows_status_filter` (filter RL → only RL reviewers with open reviews; body lists their open reviews), `test_handin_link_purpose_gone`, `test_no_unlinked_buttons_left` (`"not yet linked"` absent from hub and Status).
- [ ] **Step 2–4:** FAIL → implement → PASS.
- [ ] **Step 5:** Commit `feat(documents): reminder messages and Remind reviewers; drop the hand-in link message`; push.

### Task 11: Routes, matrices, full suite, environment, PR

**Files:**
- Modify: `core/tests/test_access_matrix.py`, `tests/test_urls.py`, `tests/helpers.py`, `core/tests/test_reachability.py`, `core/tests/test_choosers_are_picklists.py`, browser tests under `tests/browser/` (replace `test_mail_and_materials.py` with a documents flow: add document from template, hand in as team via View as team, review, see Ranking), `docs/DESIGN.md`/`docs/deploy.md` mentions, `demo_local/views.py` (no `portal_token`).
- [ ] **Step 1:** Update matrices so every `documents:`, `cabinet:`, `portal:`, `surveys:` route has a decision.
- [ ] **Step 2:** `uv run pytest -q -n auto` → all PASS; `uv run ruff check . && uv run ruff format --check .` → clean; browser suite per `tests/browser` README → PASS.
- [ ] **Step 3:** Rebuild env: `docker compose -p rcj-test -f compose.yml -f demo_local/compose.demo.yml down -v && … up -d --build`; open `http://localhost:8001/demo/accounts/`, sign in as admin, load Documents hub, Ranking, Cabinet → 200.
- [ ] **Step 4:** Commit, push, open draft PR (`gh pr create --draft`) with body per `pr` skill: `Refs #402`; mention the design doc.
