# People and accounts, phase 1 (standalone) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** One Person record per human per tournament, one tournament role list whose roles may carry a fixed permission set, the referee as a soccer add-on of a person, one "People" area with a "Volunteer applications" page and a short volunteer form.

**Architecture:** One PR (user, 2026-11-20) built in four stages; each stage ends with the full suite green and a push, so CI checks every stage:
1. `Volunteer` becomes `Person` (rename, keeps data), `VolunteerRequest` folds into it.
2. `VolunteerRole` becomes `Role`, `VolunteerAssignment` becomes `RoleAssignment`, `StaffGrant` folds into role assignments; capabilities come from assignments.
3. `soccer.Referee` hangs on a Person; its identity fields go.
4. The People pages, the applications page and the new form.

Clean cutover in every stage: callers migrate, old names are deleted, no aliases or delegate properties.

**Tech Stack:** Django 5, pytest + pytest-django + factory_boy, ruff, Playwright browser tests (`scripts/browser-tests.sh`).

**Spec:** `docs/superpowers/specs/2026-11-20-people-and-accounts-design.md` (phase 1 only).

## Global Constraints

- Phase 1 has no `people_source` setting and no slot manager fields (`source`, `slot_manager_person_id`, `from_sync`, `status=removed`).
- Words follow `docs/GLOSSARY.md`; `core/tests/test_glossary_words.py` must pass: "Sign in", "Approve / Decline", "volunteers", "role" (on site) vs "permissions" (what someone may change), button words (Save, Create <thing>, Add <thing>, Delete, Remove, Cancel), US spelling, never "staff" on pages a non-staff user reaches.
- New lists and tables follow `docs/DESIGN.md` § Filters and tables (`core/saved_filters.py`, `templates/_saved_filter_bar.html`, `filter_bar_context`, count in the bar as "x of y"). Status tabs are `page_tabs` with separate URLs, never a saved filter.
- Every new model is `audit_register`ed and tagged in `core/activity_tags.py`; personal fields of Person are masked as `Volunteer`'s are today.
- Migrations: `core` continues after the single leaf `0074_system_mail_template_drop_surveys`; `soccer` after `0069_drop_inspection_models`. Data migrations use `apps.get_model` (precedent `core/migrations/0032_team_contacts.py`) and get a migration test (precedent `core/tests/test_migration_0060_0061_step7.py`).
- Claimed issues: #551, #251. PR body: `Refs #551`, `Refs #251`, `Refs #189`, `Refs #282` one per line; `see #283`, `see #397`. Open the PR as a draft after Stage 1, mark it ready after Stage 4.
- Before each push follow the CI rule in `../AGENTS.md` (`gh run list --limit 10 --json status,headBranch`).
- Checks per task: the named test file(s) with `uv run pytest <files> -q`; per stage before the PR: `uv run ruff check . && uv run ruff format --check . && uv run pytest -q -n auto`.

## Review Focus

1. An applicant (`status=applied`) or declined person holding role assignments gets no capability: `staff_snapshot` counts only `status=approved` persons. Test in Task 2.2.
2. A sport committee member forging a POST cannot assign a committee role, a role of another sport, or edit a role's `permission`. Tests in Tasks 2.4 and 4.2.
3. The data migrations merge one human who is a `Volunteer`, a `Referee`, a `StaffGrant` holder and a `VolunteerRequest` author (e-mails differing only in case) into exactly one Person. Tests in Tasks 1.2, 2.3, 3.1.
4. A CatiGoal re-import creates no second Person for the same referee name, and two e-mail-less persons never collide on the e-mail constraint. Test in Task 3.3.
5. An approved person who sends the volunteer form keeps `approved` and their roles; a declined person who sends it again goes back to `applied`. Test in Task 4.4.

---

## Stage 1: Person replaces Volunteer and VolunteerRequest

### Task 1.1: Rename `Volunteer` to `Person`, add application fields

**Files:**
- Modify: `core/models_volunteer.py` → rename file to `core/models_people.py` (git mv); `core/models.py` (imports at ~1555, audit at ~1615); `core/activity_tags.py:221-226`; every importer listed by `rg "models_volunteer|\bVolunteer\b" core soccer documents rescue inspection templates`.
- Create: `core/migrations/0075_person.py`
- Test: `core/tests/test_person_model.py`; update `core/tests/factories.py` (`VolunteerFactory` → `PersonFactory`).

**Interfaces:**
- Produces: `core.models.Person` with
  - kept fields (from `Volunteer`): `tournament` (related_name `people`), `external_id`, `first_name`, `last_name`, `email`, `country`, `english_proficiency`, `experience` (M2M `VolunteerEvent`), `notes`, `preferences`, `user` (related_name `person_records`), `league_type`, `disciplines`, `preferred_roles`, `created_at` (`review_time` was later replaced by per-document `documents.ReviewOffer` counts, Ruling AX);
  - removed: `gender`, `age` (and `Person.Gender`);
  - new: `status` (`Person.Status`: `applied`, `approved`, `declined`; default `approved`), `days_available` (JSON list of ISO dates), `tshirt_size` (`Person.TShirt`: `xs s m l xl xxl xxxl`, blank), `languages` (char 200, blank), `application_note` (text 1000, blank), `applied_at` (datetime, null), `decided_by` (FK User, SET_NULL, null), `decided_at` (null);
  - constraints renamed `core_person_*` (same conditions as today's `core_volunteer_*`).
- `Person.objects.in_discipline(qs, sport)` keeps today's behavior.

- [ ] **Step 1: Write the failing tests** in `core/tests/test_person_model.py`:
  - `test_status_defaults_to_approved`: `PersonFactory()` → `status == "approved"`.
  - `test_two_people_without_email_do_not_collide`: two `PersonFactory(email="")` in one tournament save.
  - `test_email_unique_per_tournament_ignoring_case`: `"A@x.org"` then `"a@x.org"` → `IntegrityError`.
  - `test_gender_and_age_are_gone`: `"gender" not in {f.name for f in Person._meta.get_fields()}` and same for `age`.
- [ ] **Step 2: Run** `uv run pytest core/tests/test_person_model.py -q` → fails (`Person` not defined).
- [ ] **Step 3: Migration** `0075_person`: `RenameModel("Volunteer", "Person")`, `RemoveField` gender and age, `AddField` the new fields, rename the four constraints, alter `user.related_name` and `tournament.related_name`. Rename `VolunteerAssignment.volunteer` to `person` here too (FK follows the rename; the model itself is renamed in Stage 2).
- [ ] **Step 4: Migrate every caller** (`rg -l "Volunteer\b|volunteer_records|\.volunteers\b"` minus `VolunteerRole`, `VolunteerEvent`, `VolunteerAssignment`, `VolunteerRequest`): views, forms (`core/forms/volunteer.py` drops `gender`, `age`), CSV import (`core/csv_import_volunteer.py` drops the gender and age columns; the template CSV drops them too), `documents/auto_assign.py`, `soccer/past_events.py`, `core/mixins.py:77`, audience, mail recipients, templates. Audit mask list becomes `country, notes, preferences, external_id, languages, application_note`.
- [ ] **Step 5: Update `docs/data-protection.md`** (Volunteer → Person; gender and age no longer stored; new application fields).
- [ ] **Step 6: Run** `uv run pytest core/tests/test_person_model.py core/tests/test_volunteer_views.py core/tests/test_volunteer_csv_import.py core/tests/test_volunteer_forms.py documents/tests -q` → pass. Delete tests that only assert gender/age handling.
- [ ] **Step 7: Commit** `refactor(people): Volunteer becomes Person`.

### Task 1.2: Fold `VolunteerRequest` into `Person`

**Files:**
- Create: `core/migrations/0076_requests_to_people.py`, `core/tests/test_migration_0076_requests_to_people.py`
- Modify: `core/models.py:601-670` (delete `VolunteerRequest`), `core/views/volunteer_request.py`, `core/views/join.py`, `core/volunteer_requests.py`, `core/volunteer_peers.py`, `core/context_processors.py:220`, `core/views/staff.py`, `core/views/tournament.py:85`, `core/admin.py:146`, `core/activity_tags.py:186`, `templates/staff/_waiting_for_approval.html`, `core/management/commands/seed_onboarding_demo.py`, `core/tests/factories.py` (`VolunteerRequestFactory` → `PersonFactory(status="applied")`).

**Interfaces:**
- Consumes: `Person` (Task 1.1).
- Produces: a waiting application is `Person(status="applied")`; `Person.join_link` (FK `JoinLink`, SET_NULL, null) and `Person.wants_referee` (bool, default False) carry what `VolunteerRequest.join_link` and `.referee` carried until Stage 3/4 replace them. League preferences become `preferred_roles` entries `{"rank": n, "role_name": "Referee", "league": <league name>}` ("can" leagues follow the preferred ones with higher ranks).
- `core.volunteer_requests.decidable_requests(user, tournament) -> QuerySet[Person]` keeps its name and rules, now over `Person.objects.filter(status="applied")`.

- [ ] **Step 1: Write the migration test** `test_request_and_volunteer_of_one_user_become_one_person`: before state has `Volunteer(email="Anna@x.org", user=u)` and an approved `VolunteerRequest(user=u)` with two leagues; after: one Person for `(tournament, u)`, `status == "approved"`, wishes hold both leagues. Also `test_pending_request_without_volunteer_becomes_applied_person` (status `applied`, `applied_at == request.created_at`, names copied, e-mail from `user.email`) and `test_denied_request_becomes_declined_person`.
- [ ] **Step 2: Run** → fails (migration missing).
- [ ] **Step 3: Write `0076`**: for each request, find Person by `(tournament, user)`, then by `Lower(email) == Lower(user.email)`; create one if none; map status `pending→applied`, `approved→approved`, `denied→declined` (never lower an existing Person's status); copy `decided_by`, `decided_at`, `join_link`, `referee→wants_referee`, `note→application_note`; then delete the model.
- [ ] **Step 4: Migrate callers** listed above to `Person(status="applied")`. `ensure_volunteer` disappears: approval sets `status="approved"`, `decided_by`, `decided_at` on the existing Person.
- [ ] **Step 5: Run** `uv run pytest core/tests/test_migration_0076_requests_to_people.py core/tests/test_volunteer_request_views.py core/tests/test_join_views.py core/tests/test_volunteer_peers.py core/tests/test_join_summary.py -q` → pass. `test_migration_0052_volunteer_requests.py` now pins removed models: delete it.
- [ ] **Step 6: Stage check** (Global Constraints commands), push per CI rule, open the draft PR "People: one person record, roles and volunteer applications".

---

## Stage 2: Roles and role assignments replace StaffGrant

### Task 2.1: `Role` and `RoleAssignment`

**Files:**
- Modify: `core/models_people.py` (`VolunteerRole` → `Role`, `VolunteerAssignment` → `RoleAssignment`), `core/models.py` (audit), `core/activity_tags.py`, `core/views/league.py:448`.
- Create: `core/migrations/0077_roles.py`
- Test: `core/tests/test_role_model.py`; factories `RoleFactory`, `RoleAssignmentFactory`.

**Interfaces:**
- Produces:
  - `Role(tournament, league=None, sport="", name, position, permission="", is_referee=False, created_at)`; related_name `roles` on Tournament. `clean()`: `permission` is `""` or a key of `core.roles.ROLES`; when set, `sport == ROLES[permission].sport`; a league forces `sport == league`'s sport; `is_referee` requires `sport == "soccer"`. Unique names as today's `VolunteerRole` constraints.
  - `Role.decided_by_sport -> str` (`sport` or `""`).
  - `RoleAssignment(person, role, granted_by=None, created_at)`; unique `(person, role)`; `clean()`: same tournament.

- [ ] **Step 1: Tests**: `test_permission_must_be_a_known_key`, `test_permission_sport_must_match_role_sport`, `test_referee_flag_only_on_soccer_roles`, `test_assignment_across_tournaments_is_invalid`.
- [ ] **Step 2: Run** → fail.
- [ ] **Step 3: Migration** `0077`: `RenameModel` both, add `sport` (backfilled from `league`), `permission`, `is_referee`, `granted_by`.
- [ ] **Step 4: Run** → pass. **Commit** `refactor(people): VolunteerRole becomes Role`.

### Task 2.2: Capabilities from role assignments

**Files:**
- Modify: `core/scopes.py` (`staff_snapshot` ~150-190, `_chair_sports` ~236, `grantable_roles` 248-262), `core/landing.py:28`, `core/audience.py:262-293`, `core/forms/team_event.py:23`, `documents/models.py:806-853` (`sync_reviewer_rows`), `documents/review_mail.py:52`, `soccer/conflict_alerts.py:86-99`.
- Test: `core/tests/test_scopes.py`, new `core/tests/test_caps_from_roles.py`; `tests/helpers.py` (`_grant_role`, `make_scorer`, `make_caller`), `core/tests/factories.py` (`StaffGrantFactory` removed, `add_staff`), `inspection/tests/factories.py:179`, `core/tests/chooser_world.py:77`.

**Interfaces:**
- Produces:
  - `core.people.permission_keys(user, tournament) -> frozenset[str]`: `permission` of roles assigned to the user's Person in that tournament where `person.status == "approved"` and `permission != ""`.
  - `StaffSnapshot.grants` keeps its meaning (permission keys), filled from `permission_keys`.
  - Test helper `tests.helpers.give_permission(user, tournament, key) -> RoleAssignment` (get-or-create Person for user, get-or-create the tournament's Role with that `permission`, assign). Every former `StaffGrantFactory(...)` call becomes `give_permission(...)`.
  - `sync_reviewer_rows(person: Person, role: Role, *, revoked: bool = False)`.

- [ ] **Step 1: Tests** in `test_caps_from_roles.py`:
  - `test_assigned_role_with_permission_gives_its_caps` (`soccer.scorekeeper` → `Cap.RESULTS_ENTER in staff_snapshot(user, tournament).caps("soccer")`).
  - `test_role_without_permission_gives_no_caps`.
  - `test_applied_person_gets_no_caps` and `test_declined_person_gets_no_caps` (Review Focus 1).
  - `test_person_in_other_tournament_gives_nothing`.
- [ ] **Step 2: Run** → fail.
- [ ] **Step 3: Implement** `permission_keys` in new `core/people.py`; switch `staff_snapshot`, `_chair_sports`, the readers listed above.
- [ ] **Step 4: Replace test helpers**, then run `uv run pytest core/tests/test_caps_from_roles.py core/tests/test_scopes.py core/tests/test_access_matrix.py documents/tests soccer/tests/test_conflict_alerts.py -q` → pass.
- [ ] **Step 5: Commit** `refactor(people): capabilities come from role assignments`.

### Task 2.3: Data migration StaffGrant → roles, default roles, join links

**Files:**
- Create: `core/migrations/0078_grants_to_roles.py`, `core/tests/test_migration_0078_grants_to_roles.py`
- Modify: `core/models.py` (delete `StaffGrant`; `Tournament.default_roles_excluded` → `Tournament.default_roles` M2M `Role`; `JoinLink.role_keys` → `JoinLink.roles` M2M `Role`), `core/default_roles.py`, `core/join_links.py`, `core/views/tournament.py` (`create_tournament`), `core/forms/tournament.py:156-210`, `core/setup_copy.py`, `core/setup_templates/*.json` if they name role keys.

**Interfaces:**
- Produces:
  - `core.people.ensure_builtin_roles(tournament) -> dict[str, Role]`: one Role per `ROLES` key (`name = ROLES[k].label`, `sport`, `permission = k`) plus one `"Referee"` role (`sport="soccer"`, `is_referee=True`), created if missing; called by `create_tournament` and by the migration.
  - `core.default_roles.default_roles_for(tournament, *, self_added: bool) -> list[Role]` replacing `default_role_keys_for`.
  - `setup_copy` copies the role list (names, sports, leagues mapped, permissions, referee flag, default flags), never people.

- [ ] **Step 1: Migration tests:**
  - `test_grant_holder_with_volunteer_record_gets_assignment_on_that_person` (Review Focus 3).
  - `test_grant_holder_without_person_gets_new_approved_person` (names from user, e-mail from user).
  - `test_excluded_defaults_become_default_role_list` (all built-ins minus `default_roles_excluded`).
  - `test_join_link_role_keys_become_roles`.
  - `test_granted_by_is_kept`.
  - `test_grant_holder_with_declined_or_pending_application_becomes_approved` (a StaffGrant always wins over an old request: the matched Person is set to `approved`, so no one loses a live permission).
- [ ] **Step 2: Run** → fail.
- [ ] **Step 3: Write `0078`** (builtin roles per tournament, persons by `(tournament, user)` then `Lower(email)`, assignments, defaults, join links; delete `StaffGrant`, `default_roles_excluded`, `role_keys`).
- [ ] **Step 4: Migrate callers** of `role_keys`, `default_roles_excluded`, `default_role_keys_for`, `configured_keys`, `chosen_role_keys`, `role_ticks` to Role objects.
- [ ] **Step 5: Run** `uv run pytest core/tests/test_migration_0078_grants_to_roles.py core/tests/test_default_roles.py core/tests/test_default_join_links.py core/tests/test_join_views.py core/tests/test_setup_copy.py -q` → pass.
- [ ] **Step 6: Commit** `refactor(people): staff grants become role assignments`.

### Task 2.4: One assign/unassign path with the permission gate

**Files:**
- Modify: `core/builtin_roles.py` → delete; its live parts move to `core/people.py`. Callers: `core/views/staff.py`, `core/views/volunteer.py`, `core/views/volunteer_peers.py`, `core/forms/volunteer.py`, `core/csv_import_volunteer.py`, `core/views/volunteer_request.py`, `core/views/join.py`.
- Test: `core/tests/test_role_assignment.py`; delete `core/tests/test_builtin_volunteer_roles.py` (bridge between two vocabularies that no longer exist).

**Interfaces:**
- Produces in `core/people.py`:
  - `assignable_roles(user, tournament) -> QuerySet[Role]`: organizers (host, region admin, site admin) all roles; a sport committee member the roles with `permission == ""` or a non-committee permission, and `sport` in their committee sports or `sport == ""` with no permission; nobody else none.
  - `assign_role(person, role, *, by) -> bool` (raises `PermissionDenied` when `role not in assignable_roles(by, …)`; creates the assignment, runs `sync_reviewer_rows`, sends the grant notice as `notify_grant` did; returns False when it already existed).
  - `unassign_role(person, role, *, by) -> bool` (same gate).
  - `may_edit_roles(user, tournament) -> bool`: organizers only (creating, renaming, setting `permission`, `is_referee`).
  - `link_people(user) -> list[Person]`: sets `user` on every Person with `Lower(email) == Lower(user.email)` and `user is None`; called from `core/views/auth.py:verify_view` (Stage 3 removes `link_referees`).

- [ ] **Step 1: Tests:**
  - `test_committee_cannot_assign_committee_role` and `test_committee_cannot_assign_role_of_other_sport` (Review Focus 2).
  - `test_committee_can_assign_scorekeeper_in_own_sport`.
  - `test_organizer_can_assign_every_role`.
  - `test_only_organizers_may_edit_roles`.
  - `test_link_people_links_all_tournaments_once` (two tournaments, case-different e-mail).
  - `test_reviewer_assigned_before_first_sign_in_gets_reviewer_rows_on_link` (`documents.Reviewer.user` is non-null: `assign_role` on a person without `user` skips the reviewer sync; `link_people` runs `sync_reviewer_rows` for each reviewer-permission assignment of the persons it links).
- [ ] **Step 2: Run** → fail. **Step 3: Implement**, migrate callers. **Step 4: Run** `uv run pytest core/tests/test_role_assignment.py core/tests/test_staff_roles.py core/tests/test_volunteer_views.py core/tests/test_volunteer_peers.py -q` → pass.
- [ ] **Step 5: Stage check**, push per CI rule.

---

## Stage 3: Referee as a soccer add-on

### Task 3.1: `Referee.person`

**Files:**
- Modify: `soccer/models/referee.py:39-157`; every reader listed by `rg "referee(s)?\.(user|first_name|last_name|login_email|login_roles|notes)|referee__(user|first_name|last_name|login_email)|referee_records" core soccer documents templates static`.
- Create: `soccer/migrations/0070_referee_person.py` (depends on `core` 0078), `soccer/tests/test_migration_0070_referee_person.py`.
- Delete: `soccer/referee_link.py` (its job is `core.people.link_people` + Task 3.2), `core/default_roles.py:stored_login_roles`.

**Interfaces:**
- Produces: `Referee.person` (OneToOne `Person`, PROTECT, related_name `referee`); `Referee` keeps `tournament`, `active`, `experience_level`, `past_events`, `organizations`, `regions`, `created_at` and its dependants; loses `first_name`, `last_name`, `notes`, `login_email`, `login_roles`, `user`. Ordering `(-experience_level nulls last, person__last_name, person__first_name, id)`. Constraint: `referee.tournament == person.tournament` in `clean()`.
- Reads become `referee.person.first_name`, `referee.person.user`, `filter(referee__person__user=...)`; `soccer/permissions.py:18` uses `referee__person__user`.

- [ ] **Step 1: Migration tests:**
  - `test_referee_and_volunteer_of_one_user_share_one_person` (Review Focus 3).
  - `test_referee_with_login_email_only_gets_person_with_that_email`.
  - `test_referee_without_email_gets_its_own_person` (two such referees → two persons).
  - `test_login_roles_become_assignments_on_the_person` (`null` → tournament defaults; list → those roles).
  - `test_referee_notes_move_to_person_notes` (appended when the person already has notes).
  - `test_existing_referee_makes_matched_person_approved` (a referee matched to an `applied`/`declined` person sets it to `approved`).
- [ ] **Step 2: Run** → fail. **Step 3: Write `0070`** (match person by `(tournament, user)`, then `Lower(login_email)`, else create `status="approved"`; assign the tournament's `is_referee` role).
- [ ] **Step 4: Migrate readers**; `RefereeFactory` builds a Person.
- [ ] **Step 5: Run** `uv run pytest soccer/tests core/tests/test_referee_views.py core/tests/test_referee_forms.py core/tests/test_audience.py core/tests/test_mail_recipients.py -q` → pass. Delete `core/tests/test_referee_login_role_choices.py` and `soccer/tests/test_referee_user_link.py` where they pin removed behavior; keep the cases that still describe sign-in linking, moved to `core/tests/test_role_assignment.py`.
- [ ] **Step 6: Commit** `refactor(referees): a referee is a person's soccer add-on`.

### Task 3.2: Referee role ⇄ referee add-on

**Files:**
- Modify: `core/people.py`, `core/views/join.py:354-387` (`enlist_referee` → `core.people.ensure_referee`), `core/forms/referee.py`, `core/views/referee.py`, `core/referee_import.py`, `core/views/referee_import.py`.
- Test: `soccer/tests/test_referee_role.py`

**Interfaces:**
- Produces:
  - `ensure_referee(person) -> Referee`: creates the add-on if missing (eligibility for the role's league, or all soccer leagues; availability from league time windows as `enlist_referee` does), reactivates an inactive one.
  - `assign_role` calls `ensure_referee` when `role.is_referee`; `unassign_role` of the person's last referee role sets `referee.active = False`.
  - The referee form and the referee CSV import create or update the Person (match by e-mail, then normalised name) and assign the tournament's referee role.

- [ ] **Step 1: Tests:** `test_assigning_referee_role_creates_referee`, `test_removing_last_referee_role_deactivates_referee_with_matches`, `test_referee_form_creates_person_and_role`, `test_referee_import_matches_existing_person_by_email`.
- [ ] **Step 2–4:** run → fail, implement, run `uv run pytest soccer/tests/test_referee_role.py core/tests/test_referee_import_views.py core/tests/test_join_views.py -q` → pass. **Commit.**

### Task 3.3: CatiGoal and seeds

**Files:** `soccer/catigoal/committer.py:349-353`, `soccer/catigoal/replay.py:296`, `soccer/management/commands/seed_demo.py:328-343`, `core/management/commands/seed_onboarding_demo.py`.

**Interfaces:**
- Produces: `core.people.referee_by_name(tournament, first_name, last_name) -> Referee`: an existing referee whose person has those names (case-insensitive, trimmed), else a new Person (`email=""`, `status="approved"`) + referee role + `ensure_referee`.

- [ ] **Step 1: Test** in `soccer/tests/test_catigoal_committer.py`: `test_reimport_does_not_duplicate_referee_people` (import twice → one Person per name; two different names without e-mail → two persons, no `IntegrityError`) (Review Focus 4).
- [ ] **Step 2–4:** run → fail, implement, run `uv run pytest soccer/tests/test_catigoal_committer.py soccer/tests/test_import_catigoal_command.py soccer/tests/test_seed_demo_command.py -q` → pass.
- [ ] **Step 5: Stage check**, push per CI rule.

---

## Stage 4: People pages, volunteer applications, volunteer form

### Task 4.1: Sidebar group and URLs

**Files:**
- Modify: `templates/_sidebar.html:52-78`, `core/nav_sections.py:32-55`, `core/tournament_urls.py` (volunteer and staff routes), `core/wizard.py:96-99`, `core/sports.py:108-114`, `core/context_processors.py:218-223`.
- Test: `core/tests/test_sidebar.py`, `tests/browser/test_sidebar_roles.py`.

**Interfaces:**
- Produces URL names (namespace `tournament`, under `/t/<slug>/people/`): `people` (`""`), `person_create` (`new/`), `person_edit` (`<pk>/edit/`), `person_delete`, `people_import`, `people_import_confirm`, `people_import_template`, `roles` (`roles/`, the role list editor, was `volunteer_setup`), `role_create`, `role_edit`, `role_delete`, `applications` (`applications/`), `applications_approved` (`applications/approved/`), `applications_declined` (`applications/declined/`), `application_decide` (`applications/<pk>/decide/`), `join_links` (`join-links/`). Old names `volunteer_*`, `staff_roles`, `join_settings`, `volunteer_request_decide`, `volunteer_peer_roles` are deleted. `nav_section_key == "people"`.
- Sidebar: one item "People" (shown with `Cap.STAFF_GRANT` or `Cap.VOLUNTEERS_MANAGE` or `Cap.TOURNAMENT_VOLUNTEERS_MANAGE`) with nested "Everyone", "Volunteer applications" (badge = applied count decidable by the viewer, the former `nav_request_count`), "Join links", "Roles" (organizers only). Wizard step label "People".

- [ ] **Step 1: Tests:** `test_people_group_replaces_volunteers_and_volunteer_accounts` (no "Volunteer Accounts" text, one "People" item), `test_applications_badge_counts_decidable_applied_people`, `test_roles_link_only_for_organizers`.
- [ ] **Step 2–4:** run → fail, implement, run `uv run pytest core/tests/test_sidebar.py core/tests/test_role_link_crawl.py core/tests/test_people_step.py -q` → pass. **Commit.**

### Task 4.2: Everyone page

**Files:**
- Modify: `core/views/volunteer.py` → `core/views/people.py` (git mv); `templates/volunteer/*` → `templates/people/*`; `core/views/staff.py` (hosts, inherited region admins and the invite form move to the Everyone page; the rest is deleted with `templates/staff/roles.html`, `static/js/staff_roles.js`); `static/js/volunteer.js` → `static/js/people.js`.
- Test: `core/tests/test_people_views.py` (from `test_volunteer_views.py` and the still-valid cases of `test_staff_roles.py`, `test_volunteer_accounts_e1.py`).

**Interfaces:**
- Produces: `PeopleListView` (filter bar per DESIGN: name/e-mail search, role, league, sport, "without roles"; `FilterSpec(key="people")`; `count_label` noun "people"), the role grid assigning through `core.people.assign_role`/`unassign_role` only, "Add person" by e-mail with roles (`person_create`). Sport-scoped lists `soccer:volunteers`/`rescue:volunteers` become `PeopleListView` with `?sport=` preset, renamed `soccer:people`/`rescue:people`.

- [ ] **Step 1: Tests:** `test_everyone_lists_hosts_committee_volunteers_and_referees`, `test_grid_post_by_committee_for_committee_role_is_forbidden` (Review Focus 2), `test_add_person_by_email_with_roles`, `test_filter_is_saved_and_restored`.
- [ ] **Step 2–4:** run → fail, implement, run `uv run pytest core/tests/test_people_views.py core/tests/test_list_filters.py core/tests/test_access_matrix.py -q` → pass. **Commit.**

### Task 4.3: Volunteer applications page

**Files:**
- Create: `core/views/applications.py`, `templates/people/applications.html`, `templates/people/_application_row.html`, `core/people_nav.py` (the three `page_tabs`).
- Modify: `core/volunteer_requests.py` → `core/applications.py` (decider rules unchanged: organizers; committee of the sport of a wished role; the peer switches `volunteers_may_decide_requests`, `referees_may_decide_requests` as today).
- Test: `core/tests/test_applications.py` (from `test_volunteer_request_views.py`, `test_volunteer_nonref_approval.py`).

**Interfaces:**
- Produces: three views over `Person` with `status` `applied` / `approved` (with `applied_at` set) / `declined`; columns name, ranked wishes, days available, T-shirt size, languages, note, action. `application_decide` POST `decision=approve` with `roles=[ids]` (pre-filled with the first wish's role when it exists) → `status="approved"`, `decided_by`, `decided_at`, `assign_role` for each; `decision=decline` → `status="declined"`. Approve and decline e-mails as `_notify_approved`/`_notify_denied` today. Filter bar per tab (`FilterSpec(key="applications")`: name search, wished sport, wished role, day).

- [ ] **Step 1: Tests:** `test_tabs_are_separate_urls_and_waiting_is_default`, `test_approve_assigns_picked_roles_in_one_step`, `test_committee_decides_only_own_sport_wishes`, `test_decline_sends_decline_message`, `test_saved_filter_never_hides_status` (the tab, not the filter, chooses status).
- [ ] **Step 2–4:** run → fail, implement, run `uv run pytest core/tests/test_applications.py -q` → pass. **Commit.**

### Task 4.4: The volunteer form

**Files:**
- Modify: `core/views/volunteer_request.py` → `core/views/volunteer_form.py`; `templates/volunteer/request.html` → `templates/people/volunteer_form.html`; `core/forms/join.py` (`VolunteerRequestForm` → `VolunteerForm`), `core/views/join.py` (a join link opens the same form with its roles preset; `auto_approve` approves at once with them).
- Test: `core/tests/test_volunteer_form.py`.

**Interfaces:**
- Produces: `/t/<slug>/volunteer/` (name `tournament:volunteer_form`), sign-in first via the existing `redirect_to_login` round trip (`core/views/auth.py`, `session["login_next"]`); form fields `first_name`, `last_name`, `gender` and `age` (both optional), `wish_1`, `wish_2`, `wish_3` (Role choices of the tournament, 2 and 3 optional, no duplicates), `days_available` (checkboxes, one per tournament day), `tshirt_size`, `languages`, `application_note`. Saves `preferred_roles` as `[{"rank": n, "role_name": role.name, "league": role.league.name or None}]`, sets `applied_at`. Open only while `tournament.accepts_volunteer_requests`.
- Behavior on an existing Person (Review Focus 5): `approved` → application fields update, status and roles unchanged; `applied` → fields update; `declined` → fields update and status back to `applied`.

- [ ] **Step 1: Tests:** `test_anonymous_visitor_is_sent_to_sign_in_and_back`, `test_submit_creates_applied_person_with_wishes`, `test_approved_person_keeps_status_and_roles`, `test_declined_person_reapplies`, `test_duplicate_wishes_rejected`, `test_closed_tournament_shows_closed_page`.
- [ ] **Step 2–4:** run → fail, implement, run `uv run pytest core/tests/test_volunteer_form.py core/tests/test_auth_views.py core/tests/test_join_views.py -q` → pass. **Commit.**

### Task 4.5: Words, docs, browser tests

**Files:** `docs/GLOSSARY.md` (replace "Volunteer Accounts" with "People": the area where every person of a tournament and their roles live; add "Volunteer application": what a volunteer sends with the volunteer form, and remove the open conflict line), `docs/data-protection.md`, `docs/DESIGN.md` if it names the old pages, `tests/browser/test_volunteer_accounts.py` → `tests/browser/test_people.py` (apply as a new account, approve with a role, the role's permission shows in the sidebar), `tests/browser/test_referees.py`.

- [ ] **Step 1:** update the docs; run `uv run pytest core/tests/test_glossary_words.py -q` → pass.
- [ ] **Step 2:** write the browser test; run `scripts/browser-tests.sh tests/browser/test_people.py` → pass.
- [ ] **Step 3: Stage check**, push per CI rule, mark the PR ready; wait for lint, test shards and browser-smoke and report the three results.
