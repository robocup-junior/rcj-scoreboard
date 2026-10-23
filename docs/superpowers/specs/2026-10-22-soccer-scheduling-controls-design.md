# Soccer scheduling controls

This change combines #41, #42, #248 and the scheduling parts of #315.
Hosts need league-specific match slots and a way to make small schedule
changes during an event. Small events also need to schedule without a
referee roster.

## Settings and inherited timing

`LeagueScheduleOverrides` is an optional Soccer-owned one-to-one record.
Its nullable `match_duration` and `break_between_matches` inherit the
tournament settings. The league form edits them in minutes. Clearing
both removes the record. Existing sub-minute values are retained when
their displayed minute value is unchanged.

The duration resolver applies the match override, league override and
then tournament default. Auto-place, manual conflict checks, referee
availability and the referee-app clock use that resolver. A shorter slot
uses the existing clock adjustment that splits it into two periods.

A shared field requires the longer break of the two adjacent leagues.
Each occupancy record carries its own break. Both scheduling paths use
`field_slot_blockers`, including matches just outside a field window.
Team and referee overlap checks use the match interval without padding.
Cancelled fixtures and withdrawn forfeits release their occupied slots.
Completed fixtures remain occupied to preserve the event history.

The schedule settings add `referees_per_match`, from 0 to 3, default 1.
Auto-place and its prerequisite checklist read the same setting. Zero
places matches with a field and kickoff and leaves referee assignments
empty. The auto-placer also tries later referee availability boundaries
when the earliest field slot has too few referees.

## Manual edits and conflict policy

The stage progress board links to **Adjust schedule**. Each match has an
expandable editor for kickoff, field and referee selection. Changes to
the inputs trigger a read-only conflict preview. It names overlapping
fixtures and links to their editors. The standalone match editor offers
**Resolve automatically**, which runs the scheduler for that match only.

Manual scheduling accepts a field without availability rows. This is the
small-event path requested by #315. The whole match must still fit
within the tournament dates. Once a field has availability, the match
must fit inside one of its windows. League restrictions always apply.
The shared team, field and referee occupancy checks reject clashes.
Existing assigned referees are checked at the new kickoff too.

Manual scheduling does not require the tournament's target number of
referees. Any selected referee must be active, eligible, available and
free of team conflicts. Existing referee-assignment buttons retain their
established warning policy. Their changes now invalidate an already-open
schedule form by incrementing the match version.

The stage page supports selecting matches and shifting them by a signed
number of minutes. Validation excludes all selected old slots, then adds
the proposed slots in memory. A clash with another match or another
selected row rejects the entire batch. All rows retain their assignees
and roles unless the referee selection was explicitly changed.

## Timetable and editing workflow

The host view follows the event timetable. It groups matches by local date,
puts fixtures without a kickoff first, and keeps time, field, teams and
status together. Adjust opens an editor below the affected row. Without
JavaScript, the same link opens the full match editor.

Only matches with a kickoff and field can be selected for a batch shift.
The action shows the selected count, supports select-all and clear, and
keeps the selection visible after validation fails. A stale submission keeps
its original versions and requires a reload. On narrow content areas the
rows stack without clipping actions. Batch controls stay sticky only while
there is a selection.

The full editor separates editable values from the currently saved slot.
Automatic placement is a secondary action with its effects explained. Live
conflicts name the affected fixtures and link to their editors. The native
Check conflicts action renders the same validation in HTML and never saves.

## Access and concurrent writes

Schedule pages and preview endpoints require `schedule.edit` for the
match's league. Referee selection and automatic resolution also require
`referees.manage`. Tournament and league URL scoping applies to every
lookup. Times use the tournament timezone. Ambiguous and nonexistent
local times fail form validation.

Auto-place, manual edits, batch shifts and referee assignment changes
first lock the tournament row. Schedule writers then lock tournament-wide
match and availability rows in primary-key order, with explicit lock targets
that exclude joined stage and league rows. This serializes placements on
fields shared across stages and avoids inverting fixture-generation locks.
Fixture generation creates undated matches, so it does not need a stage lock
shared with the scheduler. Match locks and the final version check protect
against concurrent fixture deletion and result edits. Each submitted match carries its version.
The final update also compares that version and scheduled status. A stale
row returns 409 and rolls back the entire batch. Schedule changes bump
the same version as result edits. An in-flight referee-app result must
reload after a schedule change, matching existing stale-result behavior.

## Remaining integration

The availability-fill shortcut in #315 is already being implemented by
PR #340. This change keeps the existing availability fix link and does
not add a competing fill tool. The broader setup checklist in #309 is
not on the base branch. Its referee prerequisite must use
`ScheduleTemplate.referees_per_match` when integrated. These are the
remaining #315 slices.

This work uses server-rendered forms with a small preview script. It
does not add drag-and-drop scheduling, manual fixture creation from
#151, or the dropout state model from #314.
