# Rescue event workflow

This change joins map preparation, scheduling, judging and corrections.
It covers the functional work in issues #244, #246, #297, #300, #301 and
#304. Some questions from the walkthrough still need the Rescue team.

## Preparation and scheduling

Rounds and fields remain tournament-wide (D-RES-12-2 option A). Every
stage links to their shared management pages and lists missing rounds,
fields and Ready maps before scheduling. Numbered creation continues
after the highest existing number for a prefix. Single named creation
still works. Lists, pickers and generated schedules use natural order,
so R2 precedes R10.

Map status is Draft or Ready in both editors and the map list. The Line
editor has a visible Set start tile tool, searchable through "start".
The tool acts on a placed tile and records the change in undo history.
Palette names describe the route shape and scoring features, with the
original tile identifier retained to distinguish variants. Save appears
in the same position as other form actions.

Draft maps are blocked (D-RES-08-1 option A). The generator and manual run
form offer Ready maps only. CSV import rejects Draft maps. Both preview
and save resolve rows against the current stage and tournament. Save
rejects the whole preview if any row has become invalid, so a host does
not accidentally save half a schedule. Map rows are locked while saving
runs or judging, and editor/import writes take the same map lock.
Existing results remain readable when an imported or legacy map is Draft.
A played Draft map has a separate Mark map Ready action. It changes only
`is_finished` and `updated_at` under the map lock, logs the acting user,
and ignores submitted geometry, duration and other editor fields. This
recovers legacy scored maps for correction without resetting results or
changing the played course. The run edit warning links to this action.

The generator uses checkbox lists with Select all and Select none. It
explains Scrambled and Fixed Map and the one-map-per-field-per-day rule.
Scrambled remains the default. The first start defaults to 09:00 on the
first tournament date in the tournament's timezone. There is no separate
tournament day-start setting in the model, so 09:00 is an editable default.
Every generated or imported start is checked against local tournament
dates during preview and again during save. The current normalization
group generation and CSV override remain in place.

## Judging and corrections

One time field accepts mm:ss and stores seconds. Integer seconds remain
accepted for existing callers. A new or changed time past the map duration, or 10:00 for
Simulation, fails validation. The manual edit form labels adjustment as
Score adjustment (%). Unrelated score or comment corrections preserve
unchanged legacy elapsed times and scheduled starts, even if current
limits or tournament dates have changed. Changing the map also checks
the elapsed time against its duration. The minute-only date widget
preserves the original seconds when its displayed minute is unchanged.

Reset run is a distinct action. It requires the same permission, run row
lock and exact version as an edit. It changes status to Pending and
clears score, raw score, time, adjustment and judge log, including prior
confirmation. It preserves schedule details and the host's comment. It
updates the version timestamp so an older edit cannot restore the result.

Line and Maze extend the current judging form with time and confirmation
(D-RES-02-1's suggested interim work). A referee can save a score to review
it, then confirm with the team and referee to set Signed. Signing records
the confirmations and acting user in the judge log. Existing Signed and
Cancelled guards are checked under the run lock. Validation errors retain
the submitted judge events. Touch controls are larger and scoring cells
wrap within tablet width.

## Decisions that remain open

- The final Line/Maze judge layout still needs Rescue referee input. This
  change does not choose between the old CMS interface and a new layout
- Judge assignment and access follow the existing RESULTS_ENTER
  permission. Role changes belong with the separate staff-access work
- No current field is named "best attempt". Confirm what was meant in
  #244 before changing the ranking configuration or adding a field
- The "Number" box in #246 was not identified. Confirm which control was
  meant before removing dimensions or another useful editor control
- Field-model consolidation with Soccer, default round templates, public
  map exports and map PDF policy remain separate work
- Concurrent saves of the same schedule preview can still create duplicate
  runs, as on the base branch. Preview deduplication remains separate work
