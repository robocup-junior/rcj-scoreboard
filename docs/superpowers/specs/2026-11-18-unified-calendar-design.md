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

## Round 2 (user feedback 2026-11-19)
- **Responsive cards:** cards sit side by side only when they fit; on narrower screens (phones) they stack one below the other. Applies to every new page in this round.
- **Calendar page:** "Calendar item categories" and "Calendar links" buttons move from the top right into the `⋯` menu (Calendar links page kept as is). League filter uses the same pick list as the Teams filter. Filters update in place (no page reload; URL kept in sync). The grid can be resized from its bottom-right corner. Shift dialog is centred; its Preview draws the moved items on the grid with Apply / Cancel, Cancel restores. Selection bar: equal-size buttons, one badge style. Tournament/league hours tint every location column, not only soccer fields.
- **Categories page:** the add row first, then built-in categories, then custom ones.
- **Fields:** "field" = competition surface with a type per sport (Soccer 1v1, Soccer 2v2, Rescue Line, Rescue Maze; hosts may add types); rooms are locations of group room. No "table" wording in the UI.
- **Fields & rooms page:** one page (sidebar "Fields & rooms"), also in each sport's sidebar filtered to that sport; replaces rescue's old Fields page. Its calendar shows locations and venue-wide items only (no matches, runs or team items). Clicking a column header opens that location's panel (name, type, leagues, hours, Delete at the bottom); "+ Add fields" opens the same panel to add several numbered fields. No separate table.
- **Calendar item page (add/edit):** redesigned as cards (What; When and where; People; Who it is for), one action row at the bottom left (Save, Cancel, Publish, Cancel the item, Delete), warnings in one box, and a small calendar showing only the item's nearby hours and columns that follows the time as it is edited.
- **Match page:** "Choose on the calendar" removed; top-right buttons move to the bottom-left action row; sidebar highlights Schedule (not Enter results); same small calendar.
- **Rescue run page:** new overview like the match page: time, field, map, judge; the team's day as a list; the small calendar; same action row.

## Round 3 (user feedback 2026-11-19, on the demo)
- **Calendar toolbar:** compact drop-downs (Day incl. Whole tournament, Show by, Leagues, Teams). Calendar/List stays a two-button toggle (ruling: two options, one click, as compact as a drop-down). The former `⋯` actions become a row of normal buttons (Blocks/Every match, Select all, Select area, Hours…, Publish drafts, Calendar item categories, Calendar links, Default grid size); on phones that row folds behind one "Tools ▾" button. `⋯` becomes a small info button (eye/"i") holding only help texts and the legend.
- **Click-through polish:** Hours… has a Done button; Default grid size confirms with a short note; Reminders… opens as a centred dialog (it used to open below the grid, off screen).
- **Publish:** the button shows a ▾ when it opens a menu; the "Publish selected" pop-up is centred and renders correctly.
- **Item, run and match pages:** one column of cards. The small calendar sits inside "When and where" (time card on match/run pages); Checks and More below. Dragging in the small calendar updates Day/From/To (add and edit). Multiple times: all placed items show in the small calendar. One slot per team: the standard team pick list (grouped by league, search on top). New items start with no category. Run page: no "Judge this run" button.
- **Fields & rooms:** same filter design as the calendar; Show is the grouped multi-pick list. From a sport's sidebar: only that sport's fields plus shared rooms/other locations. "Field types" button left of "+ Add fields". Adding fields is its own page with a calendar preview of the new fields.
- **Field types page:** built-in Soccer 1v1, Soccer 2v2, Line, Maze (not deletable); add row on top; more space before Save / Back.

## Round 4 (user feedback 2026-11-20, on the demo)
- **Filter card (calendar and Fields & rooms):** the filter drop-downs and the tool buttons sit in one card: filters on the left, buttons on the right (wrapping below on narrow screens; phones keep "Tools ▾"). Toolbar buttons are a size larger (normal button size, not `btn-sm`).
- **Hours… renamed** "Open & closed times…" so the name says what it does (it paints when a field or room is open or closed).
- **No Done:** painting open/closed times saves each stroke at once (like a drag on the calendar), so the extra Done/Save step goes; the button toggles the mode off again.
- **Fields & rooms page:** the grid is resizable (same grip and per-user size as the calendar) and starts shorter (only fields matter, not the day's items). Clicking a field opens its edit card **below** the grid, not beside it.
- **Leagues that play here** (edit card and Add fields): the same compact "Leagues: all ▾" drop-down pick list as the calendar's filter, not an always-open list.
- **Add fields = edit options:** the add page offers every option the edit card has (including the "More" ones such as a test field), applied to every new field.
- **Multiple times:** the small calendar shows all placed items at once (every planned day, side by side as day groups), replacing the per-day buttons of round 3.
- **Calendar item categories page:** more space between the card and Save / Back to Calendar.
- **Publish ▾:** a menu of actions is right (user). The placeholder actions get clear names: "Public: show 'Opponent to be decided'" / "Public: show 'Winner of …'", listed only when a selected match still has an open side.
