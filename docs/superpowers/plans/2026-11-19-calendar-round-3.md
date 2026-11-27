# Calendar Round 3 Implementation Plan

**Spec:** `docs/superpowers/specs/2026-11-18-unified-calendar-design.md` § Round 3. Global constraints as in round 2 (responsive cards; glossary words; action rows bottom-left; clean cutover; input-to-output tests; screenshots 1600 and 390).

### Task 1: Calendar toolbar and Publish
Files: `templates/calendar/_component.html`, `static/js/calendar_app.js`, `static/css/calendar_app.css`.
- [ ] Drop-downs for Day, Calendar/List, Show by; Leagues/Teams pick lists unchanged.
- [ ] Former `⋯` actions as a row of buttons; `⋯` → info button with help and legend.
- [ ] Publish ▾ caret; "Publish selected" pop-up centred and rendered correctly (desktop + phone).
- Tests: browser: choosing a day from the drop-down updates the grid in place; info button shows the legend; publish pop-up is inside the viewport.

### Task 2: Item, run and match pages in one column
Files: `templates/team_events/add_events.html`, `static/js/add_events.js`, `static/js/mini_calendar.js`, `templates/rescue/run.html`, `templates/soccer/match_schedule.html`, CSS.
- [ ] One column; small calendar inside the time card; Checks, More below.
- [ ] Drag in small calendar updates Day/From/To (add + edit).
- [ ] Multiple times: all planned items in the small calendar.
- [ ] One slot per team: standard team pick list.
- [ ] New item: no category pre-selected.
- [ ] Run page: remove "Judge this run".
- Tests: browser: drag updates the inputs; several times shows N items; picking two teams in "one slot per team" plans two slots; new item form has no category ticked.

### Task 3: Fields & rooms filters, add page, field types
Files: `core/views/locations.py`, `templates/locations/*`, `core/views/field_types.py`, `templates/field/types.html`, `core/field_types.py`, migration if needed.
- [ ] Calendar-style filter row; Show = grouped multi-pick list; sport preset = that sport's fields + shared rooms/other.
- [ ] "Field types" button left of "+ Add fields".
- [ ] Add fields page with calendar preview of the new columns.
- [ ] Field types: built-in Soccer 1v1/2v2, Line, Maze not deletable; add row first; spacing before Save/Back.
- Tests: sport preset hides other sports' fields and keeps rooms; add page creates N fields and the preview shows them before saving; built-in type delete refused.
