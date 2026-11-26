# Unified Calendar Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** One calendar for every sport: one list of locations, one item shape (time, location, teams, people), runs movable, layout A with a one-row toolbar.

**Architecture:** `core.Field` becomes the single location model with a `group`; rescue fields and free-text places migrate into it. People get roles through explicit through-tables; categories declare the people they need. A provider registry feeds the one calendar page; the classic renderer goes.

**Tech Stack:** Django 6, Python 3.14 (uv), vanilla JS (`static/js/calendar_app.js`), pytest + pytest-django + factory-boy, Playwright browser tests (`scripts/browser-tests.sh`, Docker).

**Spec:** `docs/superpowers/specs/2026-11-18-unified-calendar-design.md`

## Global Constraints

- UI words: "calendar item" (never "event"), "location", "field", "hours", "Schedule automatically"; `core/tests/test_glossary_words.py` must stay green.
- Clean cutover: migrate data and every caller; delete replaced code; no shims or aliases.
- Every new model: audit/activity registries (`core/activity_tags.py`, audit scope, archive lock, setup copy where the old one was copied) updated like their predecessors; the registry tests (`test_activity_tags`, `test_audit_scope`, `test_archive_lock`, `test_no_db_only`, `test_access_matrix`) pass.
- Migrations reversible where the data allows; data migrations keep every row (no lost runs, places, staff).
- New tests are input-to-output: vary user input (posts, GET params, clicks), assert what a user sees (page, JSON the page uses, DB state shown, status). No source-text, markup-presence, constants or mocks of own code.
- Local Windows runs: 41 tests fail before any change because of glibc `%-d` strftime codes; ignore those, CI is Linux.
- Run per task: `uv run pytest -n auto -q -p no:cacheprovider <touched test files>`; `uv run ruff check . && uv run ruff format --check .` at the end of each task.
- Commit per task with Conventional Commits, `Refs #<issue>`.

## Review Focus

- A rescue field named "Line A" (no digit) migrates and saves; soccer table names keep their digit rule.
- Two old `place` texts differing only in case/whitespace ("Room B", "room b ") become one room location.
- Moving a run onto a time where its judge already judges another run warns (amber), like a referee double-booking.
- A soccer match can't be dropped on a room or rescue field; a calendar item can be dropped on any location.
- A category needing 2 interviewers with 1 assigned shows `?` on the card and in the People view, for draft and published items alike; teams/public never see staff names.

---

### Task 1: Locations: one model with groups; rescue fields migrate

**Files:**
- Modify: `core/models.py` (Field ~1187-1260), new migration in `core/migrations/`
- Modify: `rescue/models.py` (delete `RescueField`, `RescueRun.field` -> `core.Field`), new `rescue/migrations/` (data move + FK swap)
- Modify callers: `rescue/forms.py`, `rescue/views.py`, `rescue/urls.py`, `templates/rescue/fields.html`, `rescue/calendar.py`, `rescue/todo.py`, `rescue/management/commands/import_cms.py`, `core/calendar_page.py:194,352`, `core/setup_copy.py`, `core/activity_tags.py`, `core/team_schedule.py`, `core/notifications/items.py`, `rescue/tests/factories.py` and every test listed by `rg -l "RescueField|rescue_fields"`
- Modify soccer-only `Field` readers to filter `group="soccer"`: `core/hours.py`, `soccer/scheduling.py`, field setup views, `core/event_plan.py` (no: items may use any location), `core/views/calendar_api.py` move-column
- Test: `core/tests/test_locations.py` (new)

**Interfaces:**
- Produces: `Field.Group` TextChoices `SOCCER="soccer"`, `RESCUE="rescue"`, `ROOM="room"`, `OTHER="other"`; `Field.group` (default `soccer`); `Field.usable_by(league)` returns only locations of the league's own group (soccer league -> soccer fields, rescue league -> rescue fields) within its league scope; `Field.for_items(tournament)` returns every location ordered by group then number.
- Digit validators on `name`/`short_name` apply only when `group == soccer` (moved into `clean()`).

- [ ] Step 1: tests in `core/tests/test_locations.py`: posting the rescue field form with name "Line A" creates a location shown on the rescue fields page and as a column under "Rescue fields" in `calendar_data`; posting the soccer field form with "Main" (no digit) shows the existing digit error; a rescue run on "Line A" appears in the calendar data with `table` = that location's id and never on a soccer table with the same pk (the id-collision regression).
- [ ] Step 2: run, expect FAIL.
- [ ] Step 3: add `group`, migrate: for each `RescueField` create `Field(tournament, name, short_name=name[:20], group="rescue")`, repoint `RescueRun.field`, delete `RescueField`. Update all callers listed above; rescue pages keep their URLs and texts.
- [ ] Step 4: run new tests plus `rescue/tests core/tests/test_setup_copy.py core/tests/test_calendar*.py soccer/tests/test_autoplace.py soccer/tests/test_field_sharing.py`; PASS.
- [ ] Step 5: commit `feat(calendar): one location list; rescue fields become locations`.

### Task 2: Rooms: free-text places become locations

**Files:**
- Modify: `core/team_event_models.py` (drop `place`; `place_label` -> location names), migration
- Modify: `core/team_events.py`, `core/forms/team_event.py`, `core/views/team_event.py`, `core/calendar_moves.py`, `core/event_plan.py`, `core/breaks_setup.py`, `core/team_events_calendar.py`, `core/referee_calendar.py`, `core/calendar_page.py:429,612`, `soccer/catigoal/planner.py:279`, `soccer/catigoal/plan.py:111`, `soccer/catigoal/committer.py:503`, `templates/team_events/add_events.html`, `static/js/add_events.js`, tests from `rg -l "place="` under `core/tests soccer/tests`
- Test: `core/tests/test_room_locations.py` (new)

**Interfaces:**
- Consumes: `Field.Group.ROOM`.
- Produces: `core.locations.room(tournament, name) -> Field` (get or create a room, matched case-insensitively after `strip()`); the item form's "Location" is a multi-select of all locations plus "New room…" text that calls `room()`.

- [ ] Step 1: tests: data migration (via `MigrationExecutor` in a `sweep`-marked test, like existing `test_migration_*`): events with place "Room B" and " room b" end on one room location; posting the Add calendar items form with a new room name creates it and shows it as a column under "Rooms"; posting with an existing location id puts the item in that column; CatiGoal import with a pitch name creates the room/uses the field.
- [ ] Step 2: FAIL. Step 3: implement. Step 4: PASS (plus `core/tests/test_add_events_screen.py test_team_events*.py test_event_edit_screen.py soccer/tests/test_catigoal*`).
- [ ] Step 5: commit `feat(calendar): rooms are locations`.

### Task 3: People with roles; categories say who they need

**Files:**
- Modify: `core/team_event_models.py` (`EventCategory.needs`; through models for `staff_users`/`staff_referees` with `role`), `core/event_categories.py` SEED, migration
- Create: `rescue` `RunPerson(run, user, role)` model + migration; `core/people.py`
- Modify: `core/forms/team_event.py` + `templates/team_events/add_events.html` (People rows per need), `templates/team_events/categories.html` + view (edit needs), rescue run form/page (judge picker), `core/audience.py` stays reading the M2Ms
- Test: `core/tests/test_item_people.py` (new)

**Interfaces:**
- `EventCategory.needs`: JSON list `[{"role": str, "label": str, "count": int}]`. Seed: `interview` -> `[{"role":"interviewer","label":"Interviewer","count":2}]`; all others `[]`. Built-in non-event needs (not stored): match -> `{"role":"referee","label":"Referee","count": league referees_per_match}`, run -> `{"role":"rescue.judge","label":"Judge","count":1}`.
- `core.people.candidates(tournament, role: str) -> list[Person]` where `Person(key: str, name: str)`, key `"user:<id>"` or `"referee:<id>"`: role `referee` -> active `soccer.Referee`; a `core.roles.ROLES` key -> users with that `StaffGrant` plus volunteers holding it (`core.builtin_roles.holding`); any other role -> volunteers whose `VolunteerRole.name` equals the label (case-insensitive) with a user.
- `core.people.staffing(item_needs, assigned: list[tuple[role, Person]]) -> list[dict(role,label,names:list[str],missing:int)]`.
- Through tables keep `event.staff_users.set(..., through_defaults={"role": ...})` working.

- [ ] Step 1: tests: categories page posting needs "Interviewer x2" for interview, then the Add calendar items form shows two Interviewer pickers listing only people holding that role (a volunteer with custom role "Interviewer", not one with "Usher"); saving with one picked shows `missing: 1` for that item in `calendar_data`; judge picker on a run lists `rescue.judge` holders; assigning saves a `RunPerson` and the run shows the judge's name in `calendar_data`.
- [ ] Steps 2-4 as usual (plus `core/tests/test_team_events*.py test_audience*.py test_setup_copy*.py`).
- [ ] Step 5: commit `feat(calendar): people with roles on every calendar item`.

### Task 4: One feed; classic renderer removed

**Files:**
- Create: `core/calendar_feed.py` (registry), providers `soccer/calendar_feed.py`, `rescue/calendar_feed.py`, `core/team_events_feed.py`
- Modify: `core/calendar_page.py` (build from providers only; no `soccer`/`rescue` imports), `core/apps.py`, `soccer/apps.py`, `rescue/apps.py`
- Delete: `core/calendar.py`, `soccer/calendar.py` (move `table_badge`/`side_label` if still used), `rescue/calendar.py` (move `run_length` to `rescue/run_length.py` or the feed), `core/team_events_calendar.py`, `templates/calendar/page.html`, `_grid.html`, `_item.html`, `_pick.html`, `_list.html` (if only classic), `_legend.html`; classic branches in `core/views/calendar.py`; `calendar_pick_url` in `soccer/views/schedule.py` and its button in `templates/soccer/match_schedule.html`; classic tests (`test_calendar.py` build_calendar/providers, `test_calendar_pick.py`, `test_calendar_blocks.py`/`test_team_events_calendar.py` parts that use `build_calendar`)
- Test: `core/tests/test_calendar_feed.py`

**Interfaces:**
- `core.calendar_feed.register(provider)`; `Provider` protocol: `key: str` ("match", "run", "event"), `items(ctx: FeedContext) -> list[dict]`, where every item dict has the existing match/event keys plus `kind`, `table` (location id or None), `people: list[{"role","label","names","missing"}]`, `edit: bool`, `token`.
- `FeedContext(tournament, staff, visible_leagues, local)`.

- [ ] Step 1: tests: `calendar_data` for a tournament with a soccer league, a rescue league and an interview returns matches, runs and items with `people` filled; a viewer without staff rights gets no `people` names; `?classic=1` and `?pick=5` now render the normal page (no slot list).
- [ ] Steps 2-4 (plus all `core/tests/test_calendar*.py`, `soccer/tests/test_calendar_*.py`, `core/tests/test_ical*.py`).
- [ ] Step 5: commit `refactor(calendar): one feed from sport providers; drop the classic grid`.

### Task 5: Runs are movable

**Files:**
- Modify: `rescue/models.py` (`RescueRun.version` bumped on save, like `Match.version`), migration
- Create: `rescue/calendar_moves.py` (`evaluate_run_move`, `commit_run_move`)
- Modify: `core/views/calendar_api.py` (`check_items` accepts `run:<id>`; move/unplace views accept `kind=run`), `static/js/calendar_app.js` (runs draggable; shift includes runs), `rescue/calendar_feed.py` (`edit` true when user has `Cap.SCHEDULE_EDIT` in the league and not archived; `token` = version)
- Test: `rescue/tests/test_run_moves.py`

**Interfaces:**
- POST `calendar_move` with `{"kind":"run","id":..,"version":..,"day":..,"start":..,"table":..,"confirmed":[...]}` -> same reply shape as matches (`ok`, `warnings`, `errors`, `state`).
- Rules: red (refused) when target location is not a rescue field usable by the run's league; amber (confirmable) when the location already has a run/match/holding item overlapping, the team has another run/match/item overlapping, or a judge assigned to it is busy then; stale version -> 409.

- [ ] Step 1: tests with varied inputs: move to a free slot on another rescue field -> saved, page data shows new time/location, audit entry; move onto a soccer table or a room -> refused, unchanged; move overlapping another run on the same field -> warning, then saved with confirmation; judge double-booked -> warning; stale version -> 409 with fresh state; viewer without edit cap -> 403.
- [ ] Steps 2-4 (plus `rescue/tests`, `soccer/tests/test_calendar_moves.py`).
- [ ] Step 5: commit `feat(calendar): move rescue runs on the calendar`.

### Task 6: Layout A, toolbar, cards, Show by

**Files:**
- Modify: `templates/calendar/_component.html`, `templates/calendar/app.html`, `static/js/calendar_app.js`, `static/css/calendar_app.css`, `core/calendar_page.py` (`tables` gain `group`, `groupLabel`), `core/calendar_component.py`, `core/views/calendar.py` (`?by=location|people|team`)
- Modify: `core/referee_calendar.py`/`core/views/referee_calendar.py`: People view = one column per person who has a role on any visible item (referees, judges, interviewers), with referee availability painting kept; the `calendar_referees` URL redirects to `calendar?by=people`
- Test: `core/tests/test_calendar_show_by.py`, browser `tests/browser/test_calendar_layout.py`

**Interfaces:**
- `calendar_data` adds `by` and, for `by=people`, `tables` = persons `{id:"user:3", name, roles}`; for `by=team`, one column per team in the filtered leagues.
- Toolbar (one row): day tabs (incl. Whole tournament), Calendar/List, Show by Location/People/Team, Leagues filter (existing chips in a dropdown), Teams, `+ Add item`. Selection bar appears only when ≥1 item is selected (Publish, Shift, Reminders, Unplace). Hours painting, Select area, legend and help under a `⋯` menu.
- Column headers grouped: "Soccer fields", "Rescue fields", "Rooms", "Other" spanning their columns; the "Calendar items" lane keeps items without a location.
- Cards: line 1 time + code/name, line 2 teams, line 3 people (`Ref: Maria, Tomas`; missing seats as `?` in amber with amber border). Venue-wide items render as bands across all columns.

- [ ] Step 1: tests: `?by=people` with a referee on a match and an interviewer on an interview returns both as columns and their items in their columns; `?by=team&team=<id>` returns that team's match, run and interview; browser test: page shows one toolbar row before the grid, grouped headers, and a card with `?` for a missing interviewer; selecting an item shows the selection bar.
- [ ] Steps 2-4 (plus `core/tests/test_calendar_app.py test_referee_calendar*.py`, browser `-k calendar`).
- [ ] Step 5: screenshots (day view, whole tournament, People, Team) at 1600x1000 against the dev server; fix what looks broken (overlaps, truncation, empty columns).
- [ ] Step 6: commit `feat(calendar): layout A with grouped locations, people on cards, Show by`.

### Task 7: Docs

- [ ] `docs/GLOSSARY.md`: add "location group" (Soccer fields, Rescue fields, Rooms, Other) and "people needed" if new UI words appear.
- [ ] `docs/DESIGN.md`: a short "Calendar" section (card anatomy, toolbar rule: one row, actions only on selection).
- [ ] README feature line for scheduling mentions rooms and runs.
- [ ] Commit `docs(calendar): unified calendar`.
