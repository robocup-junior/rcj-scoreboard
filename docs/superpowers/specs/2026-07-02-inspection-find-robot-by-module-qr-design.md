# Inspection find robot by module QR — design

## 1. Problem

Inspectors working from a league inspection dashboard such as
`/t/rcji26/leagues/V/inspection/` currently have to find the correct team and
robot manually before recording inspection. The physical QR code available at the
robot identifies the robot's module by MAC address, not the scoreboard robot URL.
Because modules are already registered and assigned to robots in this app, the
inspection dashboard can resolve that scanned MAC to the robot and navigate the
inspector directly to the correct robot inspection page.

## 2. Goals / non-goals

**Goals**

- Add a way on the league inspection dashboard to scan a module QR code and open
  the robot currently assigned to that module.
- Keep typed MAC entry as a local fallback for inspectors who cannot or do not
  want to use the camera.
- Resolve the MAC in the browser from a server-rendered, league-scoped mapping
  of module MAC addresses to robot inspection URLs.
- Reuse the existing MAC normalization semantics from `soccer.inspection` and
  the existing QR scanner assets where practical.
- Fail closed locally with clear inline feedback for invalid, unknown,
  unassigned, wrong-league, or out-of-profile modules.

**Non-goals**

- Do not change the QR payload format. The QR remains a module MAC address.
- Do not auto-assign modules to robots from this scan flow.
- Do not add a POST endpoint or public JSON lookup API; the dashboard ships the
  necessary lookup table in its HTML.
- Do not change module registration, module edit, or robot inspection save
  semantics.

## 3. UX behavior

The league inspection dashboard gains a compact action in the existing toolbar:

- Label: `Find robot by module QR`
- Manual input: a MAC address field accepting the same formats as module
  registration (`A1:B2:C3:D4:E5:F6`, `a1b2c3d4e5f6`, dash/dot/space separated).
- Camera action: `Scan QR`, shown only when the browser supports the existing
  scanner prerequisites.
- Fallback action: `Find`, handled locally by JavaScript against the same lookup
  table as the scanner.

When a QR scan succeeds, the MAC field is filled and resolved immediately. A
typed MAC followed by `Find` uses the same local resolver. When camera support
is unavailable, the typed lookup still works as long as JavaScript is enabled.

The scan action is operational, not historical. Even if the dashboard is viewing
`?date=YYYY-MM-DD`, a successful scan redirects to today's editable robot
inspection page. Historical robot inspection pages remain reachable from the
existing robot links on past-date dashboard views.

## 4. Server-rendered lookup design

Do not add a new URL or lookup endpoint. Extend
`LeagueInspectionDashboardView.get_context_data()` so the dashboard HTML already
contains the data needed to resolve a scanned module MAC locally.

Add a context value such as:

```python
ctx["module_robot_lookup"] = [
    {
        "mac": "A1:B2:C3:D4:E5:F6",
        "url": "/t/rcji26/leagues/V/inspection/teams/123/robots/1/",
        "label": "Team Name — Robot 1",
    },
]
```

Source query:

- Query `soccer.models.Module` scoped to `tournament=self.tournament`.
- `select_related("robot", "robot__team", "robot__team__league")`.
- Include only modules with an assigned robot.
- Include only robots whose team belongs to the current league.
- Include only robots with `number <= league.inspection_profile.robots_per_team`.
- Use the existing `soccer:robot_inspection` URL for each target.

Omitted modules are deliberate:

- Unknown MAC in this tournament: absent from the lookup.
- Registered but unassigned module: absent from the lookup.
- Module assigned to another league: absent from this league dashboard lookup.
- Module assigned to a surplus robot outside `robots_per_team`: absent from the
  lookup.
- League without an inspection profile: lookup is empty.

Because the lookup contains only valid targets for the current dashboard, the
browser resolver never needs to choose between competing failure types. For the
operator, every absent MAC means: `No assigned robot in this league for <MAC>.`
Detailed assignment repair remains in the module registry.

The scan action is operational, not historical. Lookup URLs omit any dashboard
`?date=...` value and always point to today's editable robot inspection page.
Historical robot inspection pages remain reachable from the existing robot links
on past-date dashboard views.

## 5. Template and JavaScript design

- Add a local lookup control inside the existing `.mre-toolbar`.
- Do not set a network `action`; the control is resolved by JavaScript.
- Input: `<input name="mac_address" ... data-mac-scan-redirect>`.
- Keep `Find` visible for typed lookup.
- Render the lookup table in the page as safe HTML data using hidden child
  elements with `data-mac`, `data-url`, and text content for the operator label.
  This matches the project's existing data-attribute JavaScript style.

Refactor `static/js/mac_scanner.js` without changing the current registration
page behavior:

- Existing `input[data-mac-scan]` mode remains: inject `Scan QR`, fill input,
  focus input, do not submit.
- New dashboard redirect mode targets inputs marked for scan-and-redirect. It
  injects the same scanner button, fills the normalized MAC, dispatches an
  `input` event, resolves the MAC against the page-local lookup, and sets
  `window.location.href` to the matched robot URL.
- The visible `Find` button runs the same resolver for typed MACs.
- Invalid MAC text shows inline feedback: `Enter or scan a valid module MAC address.`
- A syntactically valid but absent MAC shows inline feedback:
  `No assigned robot in this league for <MAC>.`
- The scanner still ignores non-MAC QR payloads and keeps scanning.
- The scanner still creates at most one active camera stream and releases it on
  close, fill, Escape, overlay click, and camera failure.

Modify `static/css/rcj-theme.css` only if needed for toolbar spacing and inline
feedback. Reuse the existing `.mre-toolbar`, `.mre-toolbar-group`,
`.mac-scan-btn`, and scanner modal classes before adding new CSS.

## 6. Tests

Add focused Django tests for the server and template behavior:

- Dashboard renders the local lookup control and scanner assets
  (`js/jsqr.min.js` plus `js/mac_scanner.js`).
- Dashboard embeds assigned in-league module MACs with robot inspection URLs.
- Dashboard excludes unassigned modules from the local lookup.
- Dashboard excludes modules assigned to another league in the same tournament.
- Dashboard excludes modules assigned to surplus robots outside `robots_per_team`.
- Existing scanner wiring tests for robot inspection and module registry pages
  still pass.

Add JavaScript/unit coverage if the project has an established browser-JS test
hook by implementation time; otherwise keep the scanner change small and verify
the rendered HTML contract plus the existing scanner wiring tests.

No browser-only behavior is treated as a server correctness gate. The server
test pins the page-local lookup contract; the JavaScript only consumes that
contract to speed up navigation.

## 7. Security and correctness notes

- Tournament scoping is mandatory because the same physical MAC may recur across
  tournaments.
- League scoping is mandatory because a dashboard scan must never navigate an
  inspector into another league.
- No lookup endpoint exists, so scanning does not create a bookmarkable MAC
  search surface.
- The server-rendered lookup is scoped before it reaches the browser: tournament,
  league, assigned robot, and fielded robot number are all enforced in
  `LeagueInspectionDashboardView`.
- Client-side normalization is only a convenience. The embedded keys use the
  server's canonical `Module.mac_address` values.
- The flow does not mint robots. If a module points to a surplus robot, the
  lookup omits it instead of making an out-of-profile robot inspectable.
