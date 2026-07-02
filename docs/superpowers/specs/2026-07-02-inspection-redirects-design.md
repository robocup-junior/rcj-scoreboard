# Inspection save redirects — design

**Issue:** #123
**Status:** Approved for planning
**Scope:** Soccer inspection workflow in `rcj-scoreboard`.

## 1. Problem

The robot inspection form currently saves the inspection and always redirects to
the league inspection dashboard. During a normal inspection flow, that sends an
inspector back to the overview after every robot, even when the same team has
another robot that still needs attention.

The desired workflow is sequential: after saving one robot, keep the inspector on
the same team until every fielded robot is cleared. Only then return to the
inspection overview.

## 2. Goals

- After a valid robot inspection save, redirect to another same-team robot that
  still needs attention.
- Treat both missing inspections and failed inspections as needing attention.
- Treat `PASS` and `CONDITIONAL` as cleared, matching the existing inspection
  status rules.
- Return to the existing league inspection dashboard when no sibling robot needs
  attention.
- Preserve all current validation, save, photo-adoption, messages, permissions,
  and dashboard behavior.

## 3. Non-goals

- No model or migration changes.
- No change to `team_inspection_status` semantics.
- No hard blocking of matches or result entry.
- No new UI controls beyond the existing redirect behavior.
- No redirect changes for invalid form submissions; those still re-render the
  current robot page with form errors.

## 4. Redirect rule

After `RobotInspectionView.post()` successfully writes the inspection and adopts
same-day untagged photos, it checks the current team’s other fielded robots for
the current tournament day.

A sibling robot needs attention when any of these are true:

1. its `Robot` row does not exist yet for a fielded number,
2. it has no `Inspection` record for today,
3. it has an inspection record for today whose result is not in
   `Inspection.OK_RESULTS`.

`Inspection.OK_RESULTS` is the existing source of truth for cleared results:
`PASS` and `CONDITIONAL` are cleared; `FAIL` is not cleared.

If at least one sibling needs attention, redirect to that sibling’s
`soccer:robot_inspection` URL. If none do, redirect to the existing
`soccer:inspection_dashboard` URL.

## 5. Ordering

For teams with more than two fielded robots, choose the lowest-numbered sibling
that needs attention. Exclude the robot that was just saved from this redirect
candidate set.

Examples:

- Team has robots 1 and 2. Save robot 1. Robot 2 is missing today’s inspection →
  redirect to robot 2.
- Team has robots 1 and 2. Save robot 1. Robot 2 failed today → redirect to robot
  2.
- Team has robots 1 and 2. Save robot 1. Robot 2 passed or is conditional today
  → redirect to dashboard.
- Team has robots 1, 2, and 3. Save robot 2. Robots 1 and 3 both need attention
  → redirect to robot 1 because it is the lowest-numbered sibling needing
  attention.
- Team has one fielded robot. Save it → redirect to dashboard.

## 6. Implementation shape

Keep this local to `RobotInspectionView`; no new domain abstraction is needed for
a single workflow decision.

Add a private helper such as
`_next_uncleared_robot_number(profile, robot, date) -> int | None`.

The helper should:

- iterate over fielded numbers `1..profile.robots_per_team`, excluding
  `robot.number`,
- query existing same-team robots and their inspection results for the given
  date,
- return the first number whose robot row or cleared inspection is missing,
- return `None` when all siblings are cleared.

The POST success branch then uses the helper:

- number returned → redirect to `soccer:robot_inspection` for the same team and
  that number,
- `None` returned → redirect to `soccer:inspection_dashboard` as today.

This keeps the redirect decision after the database write, so it uses current
state and behaves sensibly if another inspector saved a sibling while the form
was open.

## 7. Data flow

```mermaid
flowchart TD
    A[POST robot inspection form] --> B{form valid?}
    B -- no --> C[re-render current robot page with errors]
    B -- yes --> D[save/update today's Inspection]
    D --> E[save measurements]
    E --> F[adopt same-day untagged photos]
    F --> G[find sibling robot needing attention]
    G -- found --> H[redirect to sibling robot inspection page]
    G -- none --> I[redirect to league inspection dashboard]
```

## 8. Error handling and permissions

The existing scoping and permission rules stay in force:

- `_RobotScopedMixin.get_robot()` continues to reject out-of-profile robot
  numbers and cross-league teams.
- The redirect target uses the same URL pattern and therefore the same access
  checks as a manually opened sibling robot page.
- Invalid forms still produce no inspection write and no redirect to a sibling.
- A missing sibling `Robot` row is acceptable: the target page’s existing
  `get_robot()` path creates it lazily, as it already does for direct visits.

## 9. Tests

Add focused tests to `soccer/tests/test_inspection_record_view.py`:

- saving robot 1 redirects to robot 2 when robot 2 has no inspection today,
- saving robot 1 redirects to robot 2 when robot 2 failed today,
- saving robot 1 redirects to the dashboard when robot 2 passed today,
- conditional sibling counts as cleared and redirects to the dashboard,
- single-robot teams still redirect to the dashboard,
- with three robots, the lowest-numbered uncleared sibling is chosen,
- invalid form submissions still re-render the current page and do not redirect.

The implementation should be verified with:

```bash
uv run pytest soccer/tests/test_inspection_record_view.py
```
