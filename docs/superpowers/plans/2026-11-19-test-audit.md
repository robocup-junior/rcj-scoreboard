> From draft PR #557 (branch `ci/faster-tests`, closed), kept as the input for step 2 of #556. Counts and times are from 2026-11-19; main has changed since.

# Test audit: what helps web development (draft)

Refs #556. Every test function (6,853, before parametrization; browser tests excluded) was classified from its source by a model, then spot-checked. Times are CI worker-seconds from the gate run 44534480012 (one shared-runner run, so read them as proportions).

| Category | Meaning | Tests | CI s | Proposal |
|---|---|---|---|---|
| input_output | User input through a page/form/API, checks saved data, shown output or the error message | 2041 | 1654 | keep |
| page_display | Opens a page, checks what it shows | 920 | 578 | keep |
| access_object | Access beyond route x role: own match/team/review, other tournament's object, deadline/archived/token state | 424 | 335 | keep |
| access_route | Only route x role status codes, already in the access matrix | 266 | 288 | delete (matrix covers it) |
| rule_no_http | Calls a function directly, but the rule is user-visible (scores, standings, fixtures, schedules, import parsing) | 2000 | 1554 | keep for now; replace by input/output tests per area |
| implementation | How the code is built: helpers, audit plumbing, signals, caching, locking internals, factories | 960 | 673 | delete |
| code_text | Reads source/template/JS/CSS text, naming, wording, conventions | 242 | 91 | delete |

Deleting the three "delete" rows removes 1,468 tests and about 1,050 of 5,175 CI seconds (20%).

Applied in #557 after reading each test: about 134 listed tests were kept because they turned out
to check input/output, page display, object-level access or a user-visible rule. Also kept: the
access matrix, the archive-lock sweep, the role link crawl, the reachability crawl and the
visibility matrix's reader test (its doc-sync test went). The "rule called directly" tests stay
until input/output tests replace them; the activity-log guard (`tests/audit_guard.py`) stays.

Kept or restored on review, although listed for deletion below: the "implementation" label also
caught regression tests for security, privacy, external API contracts and locking, which no
other test covers. These stay on the per-push gate:

- referee API: `soccer/tests/test_api_guard.py`, `test_api_ratelimit_keys.py`, the auth and 429
  tests in `test_api_auth.py`, the recovery and lock tests in `test_api_match_result.py`, and
  `core/tests/test_ratelimit_keys.py` (the referee app parses the 401/429 bodies);
- logs and the activity log: `core/tests/test_logging_filters.py` and `test_audit_scope.py`
  (token redaction, password and volunteer masking, entries naming another tournament);
- locking on PostgreSQL: `soccer/tests/test_schedule_locking.py`,
  `test_knockout_fill_locking_pg.py`, `test_swiss_pairing_locking_pg.py`,
  `core/tests/test_notifications_outbox_pg.py`, and the lock rechecks in
  `core/tests/test_archive_under_lock.py`;
- mail: `core/tests/test_notifications_outbox.py` (send once, limits, retries, stale claims,
  test mode), `test_notification_action_retention.py`, `test_notification_long_mailing_key.py`;
- production commands: `core/tests/test_activity_backfill.py`,
  `soccer/tests/test_audit_schedule_templates_command.py`, and the refusal tests (no DEBUG,
  archived, not ours) of `seed_onboarding_demo`, `seed_demo`, `seed_inspection_demo` and
  `replay_catigoal`;
- races: the `waits_for_an_uncommitted_*` tests in `core/tests/test_autoplace_views.py`, the
  concurrent account create in `core/tests/test_auth_views.py`, and the toast claim tests in
  `core/tests/test_pending_toasts.py`;
- one test each guarding a shipped fix: rolled-back photo deletes keep the file
  (`inspection/tests/test_photos.py`), concurrent match numbers stay distinct
  (`soccer/tests/test_match_numbers.py`), tracked mail still counts against the change cap
  (`core/tests/test_notifications_planner.py`), the token mint audit leaves out the secret
  (`soccer/tests/test_referee_app_mint.py`), the calendar token stays out of the activity log
  (`core/tests/test_ical_export.py`), a second planner solve is refused
  (`soccer/tests/test_refplan_flow.py`);
- `soccer/tests/test_match_results_entry.py::test_json_requires_csrf` and the query-count test
  in `soccer/tests/test_award_ranking.py`.

## New tests

### 1. Who may open what: one access matrix, the real cast

`core/tests/test_access_matrix.py` already sends GET and POST to every URL as every caller, on a
public and a private tournament, and compares the answer with one table (`CAPABILITIES`).
That is the role-access test; the per-view `access_route` tests repeat it. Changes:

- Callers: the cast instead of all 23 role keys. Anonymous, logged-in stranger, team contact,
  site admin, host, committee, scorekeeper (also the soccer interviewer), inspector, reviewer,
  judge, referee and assigned referee. Two of a kind only where the answer differs
  (referee vs assigned referee). Roughly halves its time. The matrix also keeps the edge cases
  its gates treat differently (`EDGE_CALLERS`: inactive accounts, region admins, the combined
  scorer, reviewer rows, a soccer reviewer, an OnStage committee); the link crawls skip them.
- Add the team contact caller (portal routes).
- Keep `test_role_link_crawl.py` (no link leads a role to a refusal) and `test_reachability.py`
  (every screen a role may open is linked): together they check that the navigation matches the
  matrix.

### 2. Every form, generated: no 500, errors shown, nothing half-saved

One sweep over every route whose GET page carries a Django form, as a caller the matrix allows
to POST. Built from the form's fields, no per-form code:

- empty POST: the page comes back with an error on each required field; no row changes;
- round trip: POST the form's own initial values; success, and the page shows the same values;
- bad values per field type: text over `max_length`, letters in number fields, an end before a
  start, a choice id from another tournament; a field error, never a 500, no row changes.

### 3. Input and output per form, as data rows

For the forms that matter (tournament, league, stage, team import, referee, match result,
rescue run, document, review, inspection), one table-driven test per app. A row is: route, role,
input, expected saved values, text the result page shows; plus invalid rows with the expected
message. These rows replace the many single-case `input_output` tests of the same form.

### 4. Output pages

Standings, rankings, schedules and brackets: one world with known results, one test per page
that reads the rendered table (team, points, order) instead of calling the ranking function.
These move the `rule_no_http` tests of scoring and ranking to what users see.

## Whole files to delete (49 files, 215 tests, 227 CI s)

- `core/tests/test_activity_backfill.py` (14: implementation 14)
- `core/tests/test_audit_context.py` (10: implementation 10)
- `core/tests/test_audit_guard.py` (16: implementation 16)
- `core/tests/test_audit_migrations.py` (4: code_text 1, implementation 3)
- `core/tests/test_audit_write_paths.py` (3: implementation 3)
- `core/tests/test_auditlog_registration.py` (5: implementation 5)
- `core/tests/test_choosers_are_picklists.py` (4: code_text 4)
- `core/tests/test_command_tokens.py` (1: code_text 1)
- `core/tests/test_dialog_rules.py` (3: code_text 3)
- `core/tests/test_forms_rendering.py` (3: implementation 1, code_text 2)
- `core/tests/test_glossary_words.py` (8: code_text 7, access_route 1)
- `core/tests/test_ids.py` (2: implementation 2)
- `core/tests/test_league_stage_models.py` (6: implementation 6)
- `core/tests/test_logging_filters.py` (7: implementation 7)
- `core/tests/test_migration_audit.py` (3: implementation 3)
- `core/tests/test_mixins.py` (4: access_route 2, implementation 2)
- `core/tests/test_nav.py` (4: implementation 4)
- `core/tests/test_no_db_only.py` (5: implementation 2, code_text 3)
- `core/tests/test_notification_action_retention.py` (1: implementation 1)
- `core/tests/test_notification_long_mailing_key.py` (1: implementation 1)
- `core/tests/test_notifications_outbox_pg.py` (2: implementation 2)
- `core/tests/test_pending_toasts.py` (5: implementation 5)
- `core/tests/test_print_css.py` (4: code_text 4)
- `core/tests/test_private_tournament.py` (4: access_route 4)
- `core/tests/test_ratelimit_keys.py` (11: implementation 11)
- `core/tests/test_reachability.py` (1: access_route 1)
- `core/tests/test_reminder_widgets.py` (3: code_text 3)
- `core/tests/test_seed_demo_command.py` (3: implementation 3)
- `core/tests/test_stageround.py` (2: implementation 2)
- `core/tests/test_template_comments.py` (1: code_text 1)
- `core/tests/test_visibility_matrix.py` (2: code_text 1, access_route 1)
- `inspection/tests/test_cleanup.py` (2: implementation 2)
- `inspection/tests/test_inspection_decided_clauses.py` (2: implementation 2)
- `inspection/tests/test_seed_demo.py` (3: implementation 3)
- `inspection/tests/test_sports.py` (2: implementation 2)
- `soccer/tests/test_api_guard.py` (5: access_route 4, implementation 1)
- `soccer/tests/test_api_ratelimit_keys.py` (9: implementation 9)
- `soccer/tests/test_audit_schedule_templates_command.py` (10: implementation 10)
- `soccer/tests/test_field_availability_models.py` (1: implementation 1)
- `soccer/tests/test_knockout_fill_locking_pg.py` (1: implementation 1)
- `soccer/tests/test_refplan_solver.py` (4: implementation 4)
- `soccer/tests/test_replay_tiebreak_defaults.py` (1: implementation 1)
- `soccer/tests/test_retired_rename_active_checklists.py` (1: implementation 1)
- `soccer/tests/test_retired_rename_audit_models.py` (1: implementation 1)
- `soccer/tests/test_schedule_locking.py` (2: implementation 2)
- `soccer/tests/test_seed_demo_command.py` (8: implementation 8)
- `soccer/tests/test_swiss_pairing_locking_pg.py` (1: implementation 1)
- `tests/test_ledger_coverage.py` (5: code_text 2, implementation 3)
- `tests/test_prod_safety.py` (15: implementation 15)

## Mixed files: delete the listed tests, keep the rest (315 files)

| File | Delete | Keep |
|---|---|---|
| `core/tests/test_audit_scope.py` | implementation 25 | rule_no_http 1 |
| `core/tests/test_notifications_outbox.py` | implementation 23 | rule_no_http 11 |
| `core/tests/test_activity_tags.py` | code_text 1, implementation 20 | rule_no_http 1, input_output 4 |
| `soccer/tests/test_match_results_entry.py` | code_text 9, access_route 3, implementation 3 | page_display 19, input_output 24, rule_no_http 2, access_object 2 |
| `core/tests/test_activity_record_state.py` | implementation 13, code_text 1 | input_output 1, page_display 3, rule_no_http 1 |
| `core/tests/test_picklist.py` | implementation 5, code_text 9 | rule_no_http 2, page_display 1 |
| `core/tests/test_tournament_views.py` | code_text 6, implementation 2, access_route 6 | page_display 12, access_object 12, input_output 31 |
| `core/tests/test_todo.py` | implementation 12, code_text 1 | rule_no_http 38, page_display 1 |
| `core/tests/test_tournament_models.py` | implementation 12, code_text 1 | rule_no_http 7 |
| `core/tests/test_notifications_planner.py` | implementation 12 | rule_no_http 25 |
| `core/tests/test_rcj_js.py` | implementation 12 | rule_no_http 3 |
| `core/tests/test_activity_context.py` | implementation 11 | input_output 2 |
| `core/tests/test_page_actions.py` | code_text 11 | page_display 1 |
| `core/tests/test_stage_forms.py` | implementation 9, code_text 2 | rule_no_http 12 |
| `soccer/tests/test_match_models.py` | implementation 10 | rule_no_http 10 |
| `core/tests/test_archive_under_lock.py` | implementation 10 | input_output 35, access_object 1 |
| `core/tests/test_saved_filters.py` | implementation 10 | rule_no_http 6, input_output 4 |
| `core/tests/test_staff_roles.py` | implementation 2, code_text 2, access_route 6 | rule_no_http 10, page_display 7, input_output 18, access_object 9 |
| `core/tests/test_wizard_2a.py` | code_text 4, access_route 4, implementation 2 | page_display 7, rule_no_http 4, input_output 8, access_object 1 |
| `soccer/tests/test_matchreferee_models.py` | implementation 9 | rule_no_http 2 |
| `soccer/tests/test_match_reopen.py` | implementation 7, access_route 2 | rule_no_http 3, page_display 2, input_output 4, access_object 1 |
| `soccer/tests/test_refplan_flow.py` | implementation 8, access_route 1 | rule_no_http 21, input_output 7, page_display 2 |
| `documents/tests/test_review.py` | implementation 9 | rule_no_http 16 |
| `core/tests/test_access_matrix.py` | implementation 3, code_text 1, access_route 5 | access_object 4, input_output 1 |
| `core/tests/test_affiliation.py` | implementation 6, code_text 3 | rule_no_http 18 |
| `core/tests/test_archive.py` | access_route 4, implementation 4, code_text 1 | input_output 15, access_object 4, page_display 3 |
| `core/tests/test_join_views.py` | access_route 5, code_text 4 | page_display 10, input_output 30, access_object 8 |
| `core/tests/test_shorturl.py` | implementation 2, access_route 7 | input_output 6, page_display 2 |
| `core/tests/test_ui_components.py` | code_text 4, implementation 5 | page_display 1 |
| `soccer/tests/test_api_auth.py` | implementation 5, access_route 3 | rule_no_http 2, access_object 1 |
| `soccer/tests/test_fixtures_dispatcher.py` | implementation 8 | rule_no_http 1 |
| `soccer/tests/test_match_numbers.py` | implementation 8 | rule_no_http 7, input_output 4, access_object 1 |
| `soccer/tests/test_soccer_stage_config_models.py` | implementation 8 | rule_no_http 6 |
| `inspection/tests/test_checklists.py` | implementation 8 | rule_no_http 2 |
| `core/tests/test_audit_bulk.py` | implementation 8 | input_output 9, rule_no_http 1 |
| `core/tests/test_event_categories.py` | implementation 8 | rule_no_http 6, input_output 4, page_display 3 |
| `core/tests/test_ical_export.py` | implementation 4, access_route 4 | page_display 13, rule_no_http 3, input_output 6, access_object 5 |
| `core/tests/test_league_catalog.py` | code_text 3, implementation 5 | rule_no_http 7, page_display 1 |
| `core/tests/test_sidebar.py` | access_route 4, implementation 3, code_text 1 | rule_no_http 4, page_display 9, access_object 1, input_output 3 |
| `core/tests/test_stage_entry_views.py` | access_route 4, code_text 2, implementation 2 | page_display 16, access_object 5, input_output 23 |
| `core/tests/test_team_contact_messaging.py` | implementation 5, code_text 3 | rule_no_http 5, input_output 21, page_display 1 |
| `core/tests/test_wizard_2b.py` | implementation 1, access_route 2, code_text 5 | input_output 14, rule_no_http 3, page_display 7 |
| `soccer/tests/test_autoplace.py` | implementation 7 | rule_no_http 45 |
| `soccer/tests/test_publishing_review_fixes.py` | implementation 4, code_text 3 | input_output 3, rule_no_http 4, page_display 1 |
| `soccer/tests/test_referee_models.py` | implementation 7 | rule_no_http 6 |
| `rescue/tests/test_import_cms.py` | implementation 7 | rule_no_http 14 |
| `inspection/tests/test_photos.py` | implementation 7 | rule_no_http 8 |
| `core/tests/test_archive_lock.py` | implementation 3, access_route 3, code_text 1 | rule_no_http 1 |
| `core/tests/test_audience_tree.py` | implementation 4, access_route 1, code_text 2 | rule_no_http 16, input_output 1, page_display 1 |
| `core/tests/test_autoplace_views.py` | implementation 4, code_text 3 | rule_no_http 7, page_display 13, access_object 5, input_output 21 |
| `core/tests/test_calendar_events.py` | implementation 4, code_text 1, access_route 2 | rule_no_http 12, input_output 5, access_object 1, page_display 1 |
| `core/tests/test_default_roles.py` | implementation 5, access_route 2 | rule_no_http 16, page_display 6, input_output 16, access_object 4 |
| `core/tests/test_fixture_generation_views.py` | implementation 6, code_text 1 | rule_no_http 17, page_display 4, input_output 10 |
| `core/tests/test_forbidden_page.py` | access_route 6, code_text 1 | access_object 2 |
| `core/tests/test_mail.py` | access_route 3, implementation 4 | rule_no_http 1, input_output 34, page_display 7, access_object 9 |
| `core/tests/test_referee_import_views.py` | code_text 3, access_route 4 | input_output 50, page_display 5, access_object 1 |
| `core/tests/test_richtext.py` | implementation 7 | rule_no_http 18 |
| `core/tests/test_setup_templates.py` | implementation 7 | rule_no_http 4 |
| `core/tests/test_stage_action_permissions.py` | access_route 7 | access_object 1 |
| `core/tests/test_user_model.py` | implementation 7 | rule_no_http 1 |
| `soccer/tests/test_api_match_result.py` | implementation 6 | input_output 32, access_object 3 |
| `soccer/tests/test_referee_experience.py` | implementation 6 | rule_no_http 5, input_output 2 |
| `soccer/tests/test_schedule_changes.py` | implementation 4, access_route 1, code_text 1 | rule_no_http 39, input_output 14, access_object 1, page_display 1 |
| `soccer/tests/test_swiss_fixtures.py` | implementation 6 | rule_no_http 13 |
| `soccer/tests/test_warning_registry.py` | code_text 4, implementation 2 | rule_no_http 4, input_output 4 |
| `documents/tests/test_types.py` | access_route 1, implementation 4, code_text 1 | input_output 9, rule_no_http 2, page_display 2, access_object 3 |
| `core/tests/test_calendar_app.py` | code_text 5, implementation 1 | page_display 19, access_object 6, rule_no_http 1, input_output 2 |
| `core/tests/test_setup_options_d1.py` | implementation 1, code_text 5 | page_display 1, rule_no_http 3 |
| `core/tests/test_volunteer_request_views.py` | access_route 5, code_text 1 | access_object 13, input_output 36, page_display 19 |
| `soccer/tests/test_import_catigoal_command.py` | implementation 5 | rule_no_http 1 |
| `soccer/tests/test_inspection_gate.py` | implementation 5 | rule_no_http 10 |
| `soccer/tests/test_publishing.py` | implementation 3, access_route 1, code_text 1 | rule_no_http 9, page_display 6, input_output 7, access_object 1 |
| `soccer/tests/test_publish_changes.py` | implementation 4, code_text 1 | rule_no_http 18, page_display 3, input_output 1 |
| `soccer/tests/test_rename_retired_soccer_leagues.py` | implementation 5 | rule_no_http 2 |
| `soccer/tests/test_round_robin_fixtures.py` | implementation 5 | rule_no_http 12 |
| `soccer/tests/test_run_state.py` | implementation 5 | rule_no_http 10 |
| `rescue/tests/test_models.py` | implementation 5 | rule_no_http 8 |
| `rescue/tests/test_technical_challenge.py` | implementation 2, access_route 3 | rule_no_http 6, page_display 1, input_output 2 |
| `inspection/tests/test_checklist_editor_js.py` | implementation 5 | rule_no_http 2 |
| `inspection/tests/test_library.py` | access_route 1, implementation 4 | rule_no_http 5, input_output 7, access_object 1 |
| `inspection/tests/test_models.py` | implementation 5 | rule_no_http 6, input_output 1 |
| `documents/tests/test_models.py` | implementation 5 | rule_no_http 3 |
| `documents/tests/test_portal.py` | code_text 2, access_route 3 | access_object 8, input_output 8, page_display 2, rule_no_http 1 |
| `documents/tests/test_review_organiser.py` | access_route 1, code_text 1, implementation 3 | input_output 20, access_object 5, page_display 3, rule_no_http 8 |
| `documents/tests/test_review_resubmit.py` | implementation 5 | rule_no_http 5, input_output 6, access_object 1, page_display 3 |
| `documents/tests/test_type_differences.py` | implementation 5 | input_output 6, page_display 2, rule_no_http 3 |
| `core/tests/test_availability_paint.py` | implementation 5 | rule_no_http 4 |
| `core/tests/test_league_views.py` | access_route 3, code_text 2 | page_display 36, input_output 12, access_object 6 |
| `core/tests/test_notification_command_preview.py` | implementation 5 | rule_no_http 4 |
| `core/tests/test_notification_settings_view.py` | code_text 1, implementation 3, access_route 1 | input_output 4, page_display 5 |
| `core/tests/test_organizer_request_views.py` | access_route 5 | input_output 11, page_display 5, access_object 1 |
| `core/tests/test_referee_import_parser.py` | implementation 5 | rule_no_http 93 |
| `core/tests/test_setup_wizard.py` | access_route 2, implementation 2, code_text 1 | page_display 15, input_output 19, access_object 1 |
| `core/tests/test_team_events.py` | implementation 5 | rule_no_http 29 |
| `core/tests/test_team_import_views.py` | access_route 4, implementation 1 | input_output 34, page_display 3 |
| `core/tests/test_todo_views.py` | access_route 2, implementation 3 | page_display 11, access_object 7, input_output 10 |
| `core/tests/test_volunteer_accounts_e1.py` | access_route 3, code_text 2 | page_display 3, input_output 4, access_object 1, rule_no_http 1 |
| `soccer/tests/test_auto_seed.py` | implementation 4 | rule_no_http 22 |
| `soccer/tests/test_award_scores.py` | access_route 3, implementation 1 | input_output 10, access_object 2 |
| `soccer/tests/test_dangerously_close_threshold.py` | implementation 1, code_text 3 | rule_no_http 3, page_display 1 |
| `soccer/tests/test_fixtures_single_elim.py` | implementation 4 | rule_no_http 29, input_output 1 |
| `soccer/tests/test_format_suggestions.py` | implementation 4 | rule_no_http 25 |
| `soccer/tests/test_inspection_audit_reconstruction.py` | implementation 4 | input_output 5, access_object 1 |
| `soccer/tests/test_match_result_form.py` | implementation 4 | rule_no_http 1 |
| `soccer/tests/test_referee_auditlog.py` | implementation 4 | page_display 1, input_output 1 |
| `soccer/tests/test_refplan_model.py` | implementation 4 | rule_no_http 23 |
| `soccer/tests/test_review_step1.py` | code_text 2, implementation 2 | rule_no_http 2, input_output 10, access_object 1 |
| `soccer/tests/test_schedule_views.py` | code_text 1, access_route 3 | page_display 20, access_object 4, input_output 2 |
| `soccer/tests/test_stage_fixtures_page.py` | code_text 4 | page_display 18, input_output 5, access_object 2 |
| `soccer/tests/test_swiss_planned.py` | implementation 4 | rule_no_http 5, input_output 2 |
| `soccer/tests/test_tiebreak_order.py` | implementation 3, code_text 1 | rule_no_http 13 |
| `rescue/tests/test_inspection_gate.py` | implementation 4 | rule_no_http 6, input_output 13, access_object 1, page_display 1 |
| `rescue/tests/test_staff_access.py` | access_route 4 | input_output 1, access_object 3, page_display 1 |
| `rescue/tests/test_views.py` | access_route 4 | page_display 12, access_object 1, input_output 33, rule_no_http 1 |
| `inspection/tests/test_hub.py` | code_text 2, access_route 2 | page_display 8, input_output 9, access_object 4 |
| `inspection/tests/test_points.py` | implementation 4 | rule_no_http 5 |
| `documents/tests/test_cabinet.py` | access_route 3, implementation 1 | page_display 2, input_output 6, rule_no_http 1, access_object 1 |
| `documents/tests/test_community_award.py` | code_text 2, implementation 2 | input_output 2, page_display 1 |
| `documents/tests/test_my_reviews.py` | implementation 1, access_route 3 | page_display 5, access_object 2 |
| `documents/tests/test_template_library.py` | implementation 2, access_route 2 | input_output 8, rule_no_http 5, access_object 1 |
| `core/tests/test_activity_filters.py` | implementation 4 | page_display 5, rule_no_http 1, input_output 9 |
| `core/tests/test_auth_views.py` | implementation 1, access_route 3 | input_output 20, page_display 2, access_object 1 |
| `core/tests/test_catigoal_import_views.py` | access_route 1, code_text 3 | access_object 3, input_output 12 |
| `core/tests/test_field_forms.py` | implementation 4 | rule_no_http 17 |
| `core/tests/test_field_views.py` | access_route 4 | input_output 10, page_display 8, access_object 4 |
| `core/tests/test_format_suggestion_views.py` | implementation 1, access_route 3 | rule_no_http 2, access_object 1, page_display 5, input_output 9 |
| `core/tests/test_join_summary.py` | code_text 3, implementation 1 | rule_no_http 3, input_output 2 |
| `core/tests/test_league_forms.py` | implementation 2, code_text 2 | rule_no_http 10, page_display 2 |
| `core/tests/test_notifications_optin.py` | access_route 2, code_text 1, implementation 1 | rule_no_http 12, input_output 24, access_object 2, page_display 2 |
| `core/tests/test_outgoing_mails.py` | access_route 1, code_text 2, implementation 1 | page_display 11, input_output 12, access_object 2, rule_no_http 1 |
| `core/tests/test_pr533_ui_regressions.py` | implementation 3, code_text 1 | page_display 2, input_output 9, rule_no_http 3 |
| `core/tests/test_referee_forms.py` | implementation 3, code_text 1 | rule_no_http 17, input_output 2 |
| `core/tests/test_setup_copy.py` | implementation 4 | rule_no_http 10, input_output 2, access_object 1 |
| `core/tests/test_team_contacts_portals.py` | implementation 3, code_text 1 | rule_no_http 7, input_output 10, access_object 3, page_display 1 |
| `core/tests/test_team_views.py` | access_route 4 | page_display 5, access_object 6, input_output 8 |
| `core/tests/test_tournament_field_views.py` | access_route 4 | page_display 4, input_output 6, access_object 1 |
| `core/tests/test_wizard_navigation_save.py` | implementation 4 | input_output 4, rule_no_http 1 |
| `tests/test_urls.py` | implementation 3 | rule_no_http 1 |
| `soccer/tests/test_catigoal_committer.py` | implementation 3 | rule_no_http 24, input_output 1 |
| `soccer/tests/test_catigoal_parsing.py` | implementation 3 | rule_no_http 1 |
| `soccer/tests/test_inspection_blocking.py` | implementation 2, access_route 1 | page_display 5, access_object 4, input_output 9 |
| `soccer/tests/test_inspection_views.py` | access_route 2, code_text 1 | access_object 3, page_display 7, input_output 25 |
| `soccer/tests/test_progress_views.py` | access_route 2, implementation 1 | page_display 18, access_object 2, rule_no_http 1 |
| `soccer/tests/test_ranking_page.py` | access_route 3 | rule_no_http 4, access_object 1, input_output 2, page_display 1 |
| `soccer/tests/test_referee_app_mint.py` | access_route 2, implementation 1 | page_display 5, input_output 4 |
| `soccer/tests/test_referee_staffing.py` | implementation 2, access_route 1 | rule_no_http 7, input_output 3 |
| `soccer/tests/test_refplan_page_load.py` | implementation 3 | page_display 2, input_output 1 |
| `soccer/tests/test_replay_catigoal.py` | implementation 3 | rule_no_http 6 |
| `soccer/tests/test_soft_blocks.py` | code_text 1, implementation 2 | rule_no_http 17 |
| `soccer/tests/test_stage_series.py` | implementation 3 | rule_no_http 24 |
| `soccer/tests/test_standings_views.py` | access_route 2, code_text 1 | page_display 17, input_output 1, rule_no_http 1, access_object 2 |
| `soccer/tests/test_swiss_auto_pair.py` | implementation 2, code_text 1 | rule_no_http 7, input_output 1 |
| `soccer/tests/test_table_swap.py` | implementation 3 | rule_no_http 10 |
| `rescue/tests/test_maze_map_editor.py` | implementation 2, code_text 1 | rule_no_http 6, page_display 2, input_output 15 |
| `rescue/tests/test_ranking.py` | implementation 2, access_route 1 | rule_no_http 11, access_object 4, page_display 3, input_output 1 |
| `rescue/tests/test_simulation_stage.py` | access_route 2, implementation 1 | rule_no_http 3, access_object 1, page_display 4, input_output 6 |
| `rescue/tests/test_staff_role_access.py` | access_route 3 | access_object 1 |
| `documents/tests/test_add_document.py` | implementation 2, code_text 1 | input_output 7, rule_no_http 2, page_display 1 |
| `documents/tests/test_documents_deadlines.py` | code_text 1, implementation 2 | input_output 2, rule_no_http 3 |
| `documents/tests/test_documents_setup.py` | implementation 1, code_text 1, access_route 1 | rule_no_http 2, page_display 3, input_output 7, access_object 1 |
| `documents/tests/test_review_page.py` | code_text 1, access_route 2 | page_display 5 |
| `documents/tests/test_sport_team_services.py` | access_route 3 | access_object 5, page_display 2, input_output 1 |
| `core/tests/test_activity_views.py` | access_route 2, implementation 1 | access_object 2, input_output 6, page_display 22, rule_no_http 2 |
| `core/tests/test_archive_under_lock_pg.py` | implementation 3 | input_output 9 |
| `core/tests/test_calendar.py` | implementation 1, code_text 1, access_route 1 | rule_no_http 9, page_display 13, access_object 2, input_output 1 |
| `core/tests/test_calendar_reminders.py` | access_route 1, code_text 2 | input_output 8, page_display 1, rule_no_http 1 |
| `core/tests/test_concurrency.py` | implementation 3 | input_output 2, rule_no_http 1 |
| `core/tests/test_consistency_decided.py` | code_text 3 | input_output 1, page_display 2 |
| `core/tests/test_field_types.py` | implementation 3 | rule_no_http 4, page_display 1, input_output 1 |
| `core/tests/test_mailing.py` | implementation 3 | rule_no_http 7 |
| `core/tests/test_nav_sections.py` | implementation 3 | page_display 5 |
| `core/tests/test_people_step.py` | implementation 1, code_text 1, access_route 1 | rule_no_http 4, access_object 14, page_display 4, input_output 10 |
| `core/tests/test_referee_schedule.py` | access_route 2, code_text 1 | rule_no_http 1, page_display 6, access_object 1 |
| `core/tests/test_reminders.py` | implementation 2, access_route 1 | rule_no_http 12, input_output 7, page_display 8 |
| `core/tests/test_table_type_views.py` | implementation 2, code_text 1 | page_display 4, input_output 1, rule_no_http 1 |
| `core/tests/test_team_events_notify.py` | implementation 3 | rule_no_http 18, input_output 2, access_object 1 |
| `core/tests/test_team_events_views.py` | code_text 2, access_route 1 | input_output 22, page_display 3, access_object 5, rule_no_http 1 |
| `core/tests/test_team_portal_and_kinds.py` | implementation 1, access_route 2 | input_output 6, page_display 2, rule_no_http 2 |
| `soccer/tests/test_admin.py` | implementation 2 | input_output 3, access_object 2, page_display 2 |
| `soccer/tests/test_advance_stage.py` | code_text 1, implementation 1 | page_display 12, input_output 22, rule_no_http 4, access_object 1 |
| `soccer/tests/test_assignments.py` | implementation 2 | rule_no_http 15 |
| `soccer/tests/test_catigoal_events.py` | implementation 2 | rule_no_http 9 |
| `soccer/tests/test_catigoal_planner.py` | implementation 2 | rule_no_http 11 |
| `soccer/tests/test_fixtures_resolve.py` | implementation 2 | rule_no_http 17 |
| `soccer/tests/test_fixture_proposal.py` | implementation 2 | rule_no_http 8 |
| `soccer/tests/test_grid.py` | implementation 2 | rule_no_http 18, page_display 1 |
| `soccer/tests/test_inspection_admin_delete.py` | access_route 1, implementation 1 | input_output 1 |
| `soccer/tests/test_inspection_readonly.py` | access_route 2 | page_display 4, input_output 7, access_object 1, rule_no_http 1 |
| `soccer/tests/test_match_edit_referee_access.py` | access_route 2 | rule_no_http 4, access_object 5 |
| `soccer/tests/test_match_edit_view.py` | access_route 1, code_text 1 | page_display 5, input_output 30, access_object 1 |
| `soccer/tests/test_match_referee_views.py` | access_route 2 | input_output 9, page_display 5, access_object 3 |
| `soccer/tests/test_modules.py` | implementation 2 | rule_no_http 2 |
| `soccer/tests/test_past_events.py` | implementation 2 | rule_no_http 4, page_display 2, input_output 4, access_object 1 |
| `soccer/tests/test_proposal_planned.py` | implementation 2 | rule_no_http 10, input_output 1 |
| `soccer/tests/test_refplan_importance.py` | implementation 2 | rule_no_http 12 |
| `soccer/tests/test_schedule_template_models.py` | implementation 2 | rule_no_http 2 |
| `soccer/tests/test_team_reach.py` | code_text 1, access_route 1 | page_display 2, access_object 4 |
| `soccer/tests/test_test_tables.py` | implementation 1, code_text 1 | rule_no_http 7, input_output 2, page_display 1 |
| `rescue/tests/test_judging_line.py` | access_route 2 | input_output 8, page_display 1, access_object 1, rule_no_http 1 |
| `rescue/tests/test_league_provisioning.py` | implementation 2 | rule_no_http 1 |
| `rescue/tests/test_map_editor_polish.py` | access_route 2 | access_object 3, input_output 5, page_display 2 |
| `rescue/tests/test_ranking_overall.py` | access_route 2 | rule_no_http 11, input_output 2, access_object 1 |
| `rescue/tests/test_schedule_generator.py` | implementation 2 | rule_no_http 8 |
| `inspection/tests/test_domain.py` | implementation 2 | rule_no_http 12, page_display 1 |
| `inspection/tests/test_inspection_entry_checklists.py` | code_text 1, implementation 1 | rule_no_http 24, input_output 2 |
| `inspection/tests/test_inspection_form_js.py` | implementation 2 | page_display 1, rule_no_http 3 |
| `documents/tests/test_auto_assign_review.py` | implementation 2 | rule_no_http 11, input_output 3, access_object 1 |
| `documents/tests/test_documents_view.py` | code_text 2 | page_display 6, input_output 6 |
| `documents/tests/test_portal_drafts.py` | implementation 2 | input_output 23, access_object 3, rule_no_http 2, page_display 5 |
| `documents/tests/test_ranking_settings.py` | implementation 2 | rule_no_http 6 |
| `documents/tests/test_review_digest.py` | implementation 2 | rule_no_http 17 |
| `documents/tests/test_review_overview.py` | access_route 2 | page_display 10, access_object 1 |
| `documents/tests/test_review_todo.py` | implementation 2 | rule_no_http 9, page_display 1 |
| `documents/tests/test_type_templates_ux.py` | access_route 1, code_text 1 | input_output 6, page_display 2, access_object 2 |
| `documents/tests/test_view_as_team.py` | code_text 1, access_route 1 | page_display 2, access_object 3, input_output 5 |
| `core/tests/test_audience.py` | implementation 2 | rule_no_http 7 |
| `core/tests/test_breaks_setup.py` | code_text 1, implementation 1 | rule_no_http 5, page_display 2, input_output 2 |
| `core/tests/test_calendar_client_regressions.py` | implementation 1, code_text 1 | rule_no_http 1 |
| `core/tests/test_calendar_move_column.py` | implementation 1, code_text 1 | input_output 9, access_object 1 |
| `core/tests/test_error_pages.py` | code_text 2 | page_display 2 |
| `core/tests/test_event_edit_screen.py` | code_text 2 | page_display 3, input_output 7, access_object 1 |
| `core/tests/test_event_planner.py` | implementation 2 | rule_no_http 8 |
| `core/tests/test_field_setup.py` | code_text 1, access_route 1 | input_output 5, page_display 1, access_object 2 |
| `core/tests/test_league_select.py` | access_route 1, code_text 1 | rule_no_http 1, page_display 6, input_output 25, access_object 1 |
| `core/tests/test_mail_compose.py` | implementation 1, code_text 1 | page_display 1, input_output 13, rule_no_http 2 |
| `core/tests/test_onstage_roles.py` | access_route 1, code_text 1 | access_object 1 |
| `core/tests/test_picklist_progressive.py` | code_text 1, implementation 1 | rule_no_http 1 |
| `core/tests/test_publish_events_popup.py` | code_text 2 | input_output 5, rule_no_http 1, access_object 1 |
| `core/tests/test_referee_calendar.py` | implementation 1, code_text 1 | rule_no_http 4, page_display 7, input_output 4 |
| `core/tests/test_referee_conflicts.py` | access_route 1, implementation 1 | input_output 14, page_display 5, access_object 4 |
| `core/tests/test_regions.py` | implementation 2 | rule_no_http 5 |
| `core/tests/test_reminders_planner.py` | implementation 2 | rule_no_http 12 |
| `core/tests/test_setup_modules.py` | implementation 1, access_route 1 | page_display 3, input_output 2 |
| `core/tests/test_setup_reminders.py` | access_route 1, implementation 1 | page_display 1, input_output 6, rule_no_http 1 |
| `core/tests/test_stage_reset_label.py` | code_text 2 | rule_no_http 2 |
| `core/tests/test_team_field_stageentry_models.py` | implementation 2 | rule_no_http 5 |
| `core/tests/test_time_window.py` | implementation 2 | rule_no_http 3, input_output 5, page_display 2 |
| `core/tests/test_volunteer_forms.py` | implementation 2 | rule_no_http 16 |
| `soccer/tests/test_advance_wizard.py` | code_text 1 | input_output 29, page_display 9, rule_no_http 2, access_object 1 |
| `soccer/tests/test_award_ranking.py` | implementation 1 | rule_no_http 8, input_output 4, page_display 1 |
| `soccer/tests/test_breaks.py` | implementation 1 | rule_no_http 5 |
| `soccer/tests/test_calendar_moves.py` | code_text 1 | page_display 3, input_output 39, rule_no_http 5, access_object 5 |
| `soccer/tests/test_conflict_alerts.py` | implementation 1 | rule_no_http 6, page_display 1 |
| `soccer/tests/test_duration_change_notices.py` | implementation 1 | rule_no_http 4 |
| `soccer/tests/test_goal_cap.py` | implementation 1 | rule_no_http 11, input_output 7, page_display 1 |
| `soccer/tests/test_inspection_housekeeping.py` | implementation 1 | input_output 7, access_object 2 |
| `soccer/tests/test_inspection_pregame.py` | implementation 1 | rule_no_http 2, page_display 6, input_output 12, access_object 1 |
| `soccer/tests/test_inspection_settings.py` | access_route 1 | page_display 1, access_object 1, input_output 22 |
| `soccer/tests/test_place_overrides.py` | access_route 1 | input_output 7, rule_no_http 2, access_object 1 |
| `soccer/tests/test_published_default_duration.py` | implementation 1 | rule_no_http 3 |
| `soccer/tests/test_publish_bar.py` | implementation 1 | page_display 2, access_object 1, rule_no_http 3 |
| `soccer/tests/test_referee_user_link.py` | implementation 1 | rule_no_http 1 |
| `soccer/tests/test_rest_resolution.py` | access_route 1 | rule_no_http 8, input_output 8, page_display 2 |
| `soccer/tests/test_schedule_problems.py` | implementation 1 | rule_no_http 3 |
| `soccer/tests/test_scheduling.py` | implementation 1 | rule_no_http 2 |
| `soccer/tests/test_stage_plan.py` | implementation 1 | rule_no_http 3 |
| `soccer/tests/test_standings.py` | implementation 1 | rule_no_http 10 |
| `soccer/tests/test_table_transfer_default_hours.py` | access_route 1 | input_output 7 |
| `soccer/tests/test_team_event_scheduling.py` | implementation 1 | rule_no_http 16 |
| `soccer/tests/test_todo_results_navigation.py` | implementation 1 | page_display 1 |
| `rescue/tests/test_judging_maze.py` | access_route 1 | page_display 2, input_output 7 |
| `inspection/tests/test_editor.py` | code_text 1 | input_output 14 |
| `inspection/tests/test_inspection_photos.py` | implementation 1 | input_output 14, page_display 1, access_object 2 |
| `inspection/tests/test_status.py` | implementation 1 | rule_no_http 6 |
| `documents/tests/test_answers_tab.py` | access_route 1 | page_display 11, access_object 1 |
| `documents/tests/test_auto_assign.py` | implementation 1 | rule_no_http 10 |
| `documents/tests/test_cabinet_scope.py` | access_route 1 | input_output 4, page_display 4 |
| `documents/tests/test_documents_description.py` | code_text 1 | input_output 2 |
| `documents/tests/test_documents_review.py` | code_text 1 | input_output 7, rule_no_http 4, page_display 3, access_object 6 |
| `documents/tests/test_messages.py` | code_text 1 | input_output 4, page_display 2, rule_no_http 2 |
| `documents/tests/test_portal_form.py` | code_text 1 | page_display 2, rule_no_http 2, input_output 2 |
| `documents/tests/test_portal_layout.py` | code_text 1 | page_display 9, access_object 1 |
| `documents/tests/test_ranking_page_js.py` | code_text 1 | page_display 1 |
| `documents/tests/test_review_assignment_status.py` | access_route 1 | input_output 12, access_object 3, page_display 3 |
| `documents/tests/test_review_config_roster.py` | access_route 1 | input_output 10, page_display 1 |
| `documents/tests/test_review_saves.py` | access_route 1 | access_object 3, input_output 11 |
| `documents/tests/test_scope_and_sidebar.py` | implementation 1 | page_display 4, access_object 5, rule_no_http 1 |
| `documents/tests/test_sport_scoped_pages.py` | code_text 1 | page_display 5, input_output 1 |
| `documents/tests/test_table_sort_js.py` | implementation 1 | rule_no_http 4 |
| `core/tests/test_activity_retained_filters.py` | implementation 1 | input_output 3, rule_no_http 1 |
| `core/tests/test_add_events_screen.py` | code_text 1 | input_output 7, rule_no_http 3 |
| `core/tests/test_admin.py` | code_text 1 | input_output 8, page_display 3, rule_no_http 2 |
| `core/tests/test_builtin_volunteer_roles.py` | implementation 1 | input_output 28, page_display 1, access_object 4 |
| `core/tests/test_calendar_effective_hour_boundaries.py` | code_text 1 | rule_no_http 2 |
| `core/tests/test_calendar_range.py` | code_text 1 | rule_no_http 2 |
| `core/tests/test_dashboard_overview.py` | code_text 1 | page_display 5 |
| `core/tests/test_event_category_publication.py` | implementation 1 | rule_no_http 4 |
| `core/tests/test_health.py` | access_route 1 | page_display 1 |
| `core/tests/test_html_text.py` | code_text 1 | rule_no_http 7 |
| `core/tests/test_hours_note.py` | code_text 1 | page_display 1 |
| `core/tests/test_ical_team_referee.py` | access_route 1 | access_object 8, page_display 12, rule_no_http 2, input_output 3 |
| `core/tests/test_list_filters.py` | code_text 1 | input_output 17, access_object 2, page_display 2 |
| `core/tests/test_mail_recipients.py` | implementation 1 | rule_no_http 5 |
| `core/tests/test_mail_templates.py` | access_route 1 | rule_no_http 2, page_display 1, input_output 1 |
| `core/tests/test_notifications_item_hooks.py` | implementation 1 | rule_no_http 3 |
| `core/tests/test_notifications_log.py` | access_route 1 | access_object 6, input_output 3, page_display 1 |
| `core/tests/test_notification_held_release_audit.py` | implementation 1 | input_output 4 |
| `core/tests/test_notification_reverted_reminder.py` | implementation 1 | rule_no_http 2 |
| `core/tests/test_notification_settings_preview.py` | implementation 1 | input_output 4, rule_no_http 1 |
| `core/tests/test_numbering.py` | implementation 1 | rule_no_http 1 |
| `core/tests/test_referee_views.py` | access_route 1 | access_object 9, input_output 8, page_display 5 |
| `core/tests/test_reorder.py` | access_route 1 | input_output 5 |
| `core/tests/test_role_link_crawl.py` | access_route 1 | access_object 1 |
| `core/tests/test_scopes.py` | implementation 1 | rule_no_http 1 |
| `core/tests/test_setup_copy_event_boundaries.py` | implementation 1 | rule_no_http 4 |
| `core/tests/test_stage_entry_forms.py` | implementation 1 | rule_no_http 2 |
| `core/tests/test_stage_views.py` | access_route 1 | access_object 5, input_output 35, page_display 10 |
| `core/tests/test_tournament_visibility_switch.py` | access_route 1 | input_output 1 |
| `core/tests/test_vendored_assets.py` | implementation 1 | page_display 1 |
| `core/tests/test_volunteer_nonref_approval.py` | access_route 1 | rule_no_http 1, page_display 1, input_output 2, access_object 1 |
| `core/tests/test_volunteer_review_fields.py` | implementation 1 | rule_no_http 2 |
| `core/tests/test_volunteer_views.py` | access_route 1 | input_output 30, page_display 18, access_object 6 |
| `core/tests/test_wizard_api_save.py` | access_route 1 | input_output 1 |
| `core/tests/test_wizard_confirmation_save.py` | implementation 1 | input_output 2, rule_no_http 1 |
| `core/tests/test_wizard_middleware.py` | implementation 1 | input_output 3 |
