# Calendar Round 2 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development. Steps use checkbox (`- [ ]`) syntax.

**Goal:** Apply the user's round-2 feedback: calendar page polish, field types, one Fields & rooms page, redesigned item / match / run pages with a small calendar.

**Architecture:** Builds on `feat/calendar` (PR #554): locations are `core.Field` with `group`; one feed (`core.calendar_feed`); grid in `static/js/calendar_app.js`.

**Tech Stack:** Django 6, vanilla JS, pytest, Playwright (`scripts/browser-tests.sh`).

**Spec:** `docs/superpowers/specs/2026-11-18-unified-calendar-design.md` § Round 2

## Global Constraints
- Responsive cards: side by side only when they fit; stacked below each other on narrow screens/phones.
- UI words per `docs/GLOSSARY.md` ("calendar item", "field", "location", "room"; no "table" in UI text).
- Action rows at the bottom left of a page (Save first); no action buttons in the page's top right except navigation that already lives in the breadcrumb.
- Clean cutover: remove replaced pages/URLs/templates; migrate data.
- Tests are input-to-output; local runs only the touched test files; CI runs the rest.
- Visual check with screenshots at 1600x1000 and 390x844 (phone) on every UI task.

## Review Focus
- Filters updating in place keep the URL, back button and saved filter state right.
- Shift preview Cancel leaves no item moved (server and screen).
- A field type change keeps every soccer table's existing type and the scheduler's table-type rules.
- Deleting a field in use is refused with a clear message.
- The small calendar shows the item's own location columns even when the item has none (calendar items lane).

---

### Task 1: Calendar page polish and categories order
Files: `templates/calendar/_component.html`, `templates/calendar/app.html`, `static/js/calendar_app.js`, `static/css/calendar_app.css`, `core/views/calendar.py`, `core/views/team_event.py` (categories), `templates/team_events/categories.html`.
- [ ] `⋯` menu gains "Calendar item categories" and "Calendar links"; page-header buttons removed.
- [ ] League filter uses the shared pick list (same component as Teams).
- [ ] Filters, day tabs, Show by and Calendar/List update in place via the data endpoint; `history.replaceState` keeps the URL; no full reload.
- [ ] Grid container resizable from its bottom-right corner (height and width), size kept per user in the saved filter state.
- [ ] Shift dialog centred (`<dialog>` modal). Preview draws the shifted items as ghosts on the grid with an Apply / Cancel bar; Cancel restores; Apply posts as today.
- [ ] Selection bar: equal button sizes, one badge style.
- [ ] Hours tint: every location column gets its effective hours (tournament/league default) tint.
- [ ] Categories page: add row first, built-in categories next, custom ones last.
- Tests: data endpoint with different filters returns the same as a page load with those params; browser: changing a league chip does not reload (a `window` marker survives), shift preview + Cancel leaves times unchanged, Apply moves them; categories page order with a custom and built-in category.

### Task 2: Field types and wording
Files: `core/models.py` (`FieldType`), `core/field_types.py` / views, migrations, `templates/**` texts.
- [ ] Field types per group: Soccer 1v1, Soccer 2v2, Rescue Line, Rescue Maze, plus host-added types; rooms have no type. Existing soccer table types are kept/mapped (1v1/2v2/other).
- [ ] Rename UI "table"/"Table type(s)" to "field"/"Field type(s)"; default new soccer field name prefix "Field".
- Tests: creating fields of each type on a soccer and a rescue league; migration keeps existing types.

### Task 3: Fields & rooms page
Files: new `core/views/locations.py` + `templates/locations/page.html`, sidebar (`templates/_sidebar.html`, `core/nav_sections.py`), remove `rescue` fields page + URL + template and old field list/add pages (redirect old URLs), `static/js/calendar_app.js` (venue-only mode, clickable column headers, side panel).
- [ ] One page "Fields & rooms" under the tournament; sport entries link to it with that sport's filter.
- [ ] Calendar in venue-only mode: locations and venue-wide items only.
- [ ] Column header click opens the location panel (name, type, leagues pick list, hours note + paint, Save / Cancel / Delete bottom); "+ Add fields" panel adds N numbered fields.
- [ ] Delete refused with a message when used.
- Tests: add 3 rescue Line fields from the rescue entry; rename; delete unused; delete used refused; venue-only data has no matches/runs.

### Task 4: Small calendar, calendar item page, match page
Files: new `static/js/mini_calendar.js` (reuses `calendar_app.js` rendering in a window mode), `templates/team_events/*` (add/edit), `templates/soccer/match_schedule.html`, `soccer/views/schedule.py`, sidebar active state.
- [ ] Mini calendar: the item's day, ±90 minutes, its location columns plus neighbours of the same group (max 4), follows form time/location changes live, drag to move.
- [ ] Item page as cards (What; When and where; People; Who it is for), warnings in one box, bottom-left action row.
- [ ] Match page: "Choose on the calendar" removed, action row bottom-left, mini calendar, sidebar highlights Schedule.
- Tests: page renders the mini calendar data for an item with and without a location; match page sidebar active item is Schedule; browser: changing the time field moves the item in the mini calendar.

### Task 5: Rescue run page
Files: `rescue/views.py` (run detail/edit), new template, `rescue/urls.py`, calendar card URL for runs.
- [ ] Overview: time, field, map, judge, status; team's day list (matches, runs, items) for that day; mini calendar; bottom-left action row.
- [ ] Calendar double-click on a run opens this page.
- Tests: page lists the team's other runs and items in time order; saving a new time/field moves the run (same checks as the calendar move).

### Task 6: Docs, screenshots
- [ ] GLOSSARY: field type, Fields & rooms; DESIGN: responsive cards rule, action row rule, small calendar.
- [ ] Screenshots desktop + phone of every changed page; fix what looks wrong.
