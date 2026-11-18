# Unified calendar: locations, calendar items, people

Status: draft for approval (2026-11-18). Layout A chosen by the user.

## Why
One calendar for every sport and league. Matches (soccer), runs (rescue), interviews and any custom calendar item all have the same structure: a time, a location, teams, and the people who run it. The page must be simple.

## Goals
- One list of **locations** per tournament, grouped: soccer fields, rescue fields, rooms, other. Hosts add locations (e.g. interview rooms) from the calendar.
- Every calendar item has one shape: category, time, location(s), teams, people (role + person), scheduling effect (Normal / Try to avoid / Avoid), publish state, public tick.
- Each **calendar item category** says which people it needs: role and count (Match: referees x N from the league setting; Run: judge x 1; Interview: interviewer x 2; others: none by default, editable).
- Cards show assigned people; a missing person shows as an amber `?`.
- Layout A: one column per location, grouped under area headers; venue-wide items (lunch, ceremony) as bands across all columns.
- One-row toolbar: day tabs, Show by (Location | People | Team), Leagues filter, + Add item. Publish, Shift, Reminders appear only with a selection; legend, help and Hours painting behind a menu.
- Show by People replaces the separate referee calendar page; Show by Team shows each team's day.

## Non-goals
- One database table for matches, runs and calendar items.
- Interview scheduling rules, auto-scheduler, rooms with capacity, per-team interview status (see #550, assigned elsewhere).
- iCal import (#411). A new renderer (layout B).

## Anti-goals
- Sport names hard-coded in core calendar code.
- Two renderers (the classic `?classic=1` / `?pick=` grid is removed; picking a match's time happens on the main grid).
- Extra rows of controls or help text above the grid.

## Constraints
- Glossary: "calendar item", never "event" in UI; "location"; "field"; "hours" never prevent scheduling.
- Existing behavior kept: drag and drop, stale-edit tokens, publish state, Avoid/Try to avoid, iCal export, archive lock, audit log.
- Clean cutover: migrate data and every caller; no shims.
- Tests: input-to-output only (user input varied, observable output checked).

## Approaches
- **Chosen: unify the edges.** One location model, one people-assignment shape, one item feed; Match, RescueRun and TeamEvent keep their tables. Moderate migration, fixes the rescue-run id-collision bug (`core/calendar_page.py:352` draws runs on soccer tables).
- One table for everything: cleanest model, but rewrites soccer scheduling, ripple, referee planner, publishing and CatiGoal import; large regression risk with no visible gain.
- Redraw only: keeps three location lists and no judges.
- Layout: A (columns) chosen over B (rows): reuses `static/js/calendar_app.js`; B needs a new renderer.

## Decided how
- **Locations:** `core.Field` gains a `group` (soccer field, rescue field, room, other). `rescue.RescueField` rows migrate into `core.Field` (group rescue field) and `RescueRun.field` points at `core.Field`; `RescueField` is deleted. `TeamEvent.place` texts migrate to room locations and `place` is dropped. A location keeps name, short name, leagues that use it, hours, test flag.
- **People:** category gets `needs` (list of role + count). Assignment rows have one shape (item, person, role): soccer keeps `MatchReferee`; rescue runs and calendar items get the same shape, replacing `TeamEvent.staff_referees` / `staff_users`. Candidates: referees from the referee list; judges and interviewers from people holding that role in Volunteer Accounts.
- **Feed:** each sport registers a provider returning the common item shape; `core/calendar_page.py`, iCal export and person/location clash checks read only providers.
- **Rescue runs** become movable on the grid like matches (location + time) with the same clash checks for location, team and people.
- **Which item goes where:** any calendar item may use any location; matches only on soccer fields, runs only on rescue fields (both still limited by the location's leagues). Agent's call, accepted by the user.
- **Runs movable:** user decision 2026-11-18; replaces D-RES-03-1 ("runs are shown, never moved").

## Left to the builder
- Exact field names, migrations order, provider interface signature.
- How the People and Team views lay out columns for large tournaments (collapse, filter).
- Which existing tests change with the cutover (keep them input-to-output).
