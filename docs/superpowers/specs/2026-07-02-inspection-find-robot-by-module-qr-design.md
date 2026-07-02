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
- Keep typed MAC entry as a fallback for inspectors who cannot or do not want to
  use the camera.
- Pass the scanned or typed MAC address to a league-scoped forwarding endpoint.
- Resolve the MAC server-side, scoped to the current tournament and league.
- Reuse the existing MAC normalization semantics from `soccer.inspection` and
  the existing QR scanner assets where practical.
- Fail closed with clear dashboard messages for invalid, unknown, unassigned,
  wrong-league, or out-of-profile modules.

**Non-goals**

- Do not change the QR payload format. The QR remains a module MAC address.
- Do not auto-assign modules to robots from this scan flow.
- Do not add a public JSON lookup API; the flow is an HTML form / scanner
  navigation to a forwarding endpoint.
- Do not change module registration, module edit, or robot inspection save
  semantics.

## 3. UX behavior

The league inspection dashboard gains a compact action in the existing toolbar:

- Label: `Find robot by module QR`
- Manual input: a MAC address field accepting the same formats as module
  registration (`A1:B2:C3:D4:E5:F6`, `a1b2c3d4e5f6`, dash/dot/space separated).
- Camera action: `Scan QR`, shown only when the browser supports the existing
  scanner prerequisites.
- Fallback action: `Find`, which submits the typed MAC to the same forwarding
  endpoint as the scanner.

When a QR scan succeeds, the MAC field is filled and submitted to the forwarding
endpoint automatically. A typed MAC followed by `Find` uses the same endpoint.
When camera support is unavailable, the form remains a normal typed lookup.

The scan action is operational, not historical. Even if the dashboard is viewing
`?date=YYYY-MM-DD`, a successful scan redirects to today's editable robot
inspection page. Historical robot inspection pages remain reachable from the
existing robot links on past-date dashboard views.

## 4. Forwarding endpoint design

Add a league-scoped forwarding endpoint beside the existing inspection
dashboard:

```text
GET /t/<slug>/leagues/<abbrev>/inspection/scan/?mac_address=<MAC>
```

Django URL name:

```text
soccer:inspection_scan_robot
```

View class:

```text
InspectionScanRobotView(EditorRequiredMixin, _LeagueScopedMixin, View)
```

The endpoint does not mutate state, so GET is the right fit: scanner success and
manual `Find` both navigate to the endpoint with a `mac_address` query
parameter, and the endpoint redirects onward to the resolved robot page or back
to the dashboard with a message.

Resolution flow:

1. Read `mac_address` from `request.GET`.
2. Normalize with `soccer.inspection.normalize_mac`.
3. Validate the normalized value against `soccer.inspection.MAC_PATTERN`.
4. Query `soccer.models.Module` scoped to `tournament=self.tournament`, using a
   case-insensitive MAC comparison and `select_related("robot", "robot__team",
   "robot__team__league")`.
5. If the module is found and assigned to a robot in the current league, verify
   the robot number is within the current `LeagueInspectionProfile.robots_per_team`.
6. Redirect to `soccer:robot_inspection` with the current tournament slug,
   league abbreviation, team primary key, and robot number.
7. On every failure, add a Django message and redirect back to
   `soccer:inspection_dashboard`.

Failure cases and messages:

- Missing/invalid payload: `Scanned QR code is not a valid module MAC address.`
- Unknown module in the tournament: `No registered module with MAC <MAC>.`
- Registered but unassigned module: `Module <MAC> is registered but not assigned to a robot.`
- Assigned to a team in another league: `Module <MAC> belongs to <league/team>, not this league.`
- Assigned to a surplus robot outside the league profile's `robots_per_team`:
  `Module <MAC> belongs to a robot outside this league's inspection profile.`
- League without an inspection profile: `League is not inspectable.`

The endpoint never redirects to a robot outside the current league, even when
the scanned MAC exists elsewhere in the same tournament.

The scan action is operational, not historical. The forwarding endpoint ignores
any dashboard `?date=...` value and always redirects to today's editable robot
inspection page. Historical robot inspection pages remain reachable from the
existing robot links on past-date dashboard views.

## 5. Template and JavaScript design

- Add a lookup form inside the existing `.mre-toolbar`.
- Form method: `get`.
- Form action: `{% url 'soccer:inspection_scan_robot' slug=tournament.slug abbrev=league.abbrev %}`.
- Input: `<input name="mac_address" ... data-mac-scan-submit>`.
- Keep `Find` visible for typed lookup.

Refactor `static/js/mac_scanner.js` without changing the current registration
page behavior:

- Existing `input[data-mac-scan]` mode remains: inject `Scan QR`, fill input,
  focus input, do not submit.
- New dashboard submit mode targets inputs marked for scan-and-submit. It
  injects the same scanner button, fills the normalized MAC, dispatches an
  `input` event, and submits the enclosing GET form to the forwarding endpoint.
- The visible `Find` button is the normal form submit path for typed MACs.
- The scanner still ignores non-MAC QR payloads and keeps scanning.
- The scanner still creates at most one active camera stream and releases it on
  close, fill, Escape, overlay click, and camera failure.

Modify `static/css/rcj-theme.css` only if needed for toolbar spacing. Reuse the
existing `.mre-toolbar`, `.mre-toolbar-group`, `.mac-scan-btn`, and scanner
modal classes before adding new CSS.

## 6. Tests

Add focused Django tests for the server and template behavior:

- Dashboard renders the lookup form, its `soccer:inspection_scan_robot` action,
  and scanner assets (`js/jsqr.min.js` plus `js/mac_scanner.js`).
- Assigned module MAC redirects to the correct `soccer:robot_inspection` URL.
- Lowercase/unseparated MAC input resolves through server-side normalization.
- Unknown MAC returns to the dashboard with the unknown-module message.
- Invalid QR payload returns to the dashboard with the invalid-MAC message.
- Unassigned module returns to the dashboard with the unassigned message.
- Module assigned to another league in the same tournament does not redirect and
  shows the wrong-league message.
- Module assigned to a surplus robot outside `robots_per_team` does not redirect.
- Existing scanner wiring tests for robot inspection and module registry pages
  still pass.

No browser-only behavior is treated as the sole correctness gate. The lookup
form works as a normal GET form, and the JavaScript only improves entry speed.

## 7. Security and correctness notes

- Tournament scoping is mandatory because the same physical MAC may recur across
  tournaments.
- League scoping is mandatory because a dashboard scan must never navigate an
  inspector into another league.
- The endpoint is editor-gated and league-scoped; it is a redirecting HTML
  workflow, not a JSON data API.
- Server-side resolution enforces tournament, league, assigned robot, and
  fielded robot number before generating the robot URL.
- The server is the source of truth for normalization, validation, module
  assignment, and robot URL generation. Client-side normalization is only a
  convenience.
- The flow does not mint robots. If a module points to a surplus robot, the
  endpoint rejects it instead of making an out-of-profile robot inspectable.
