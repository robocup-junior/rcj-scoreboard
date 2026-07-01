# Per-robot Inspection Status Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Expose each fielded robot's own inspection status + comment in the referee match payload, and show per-robot rows in the app's "Load match?" dialog.

**Architecture:** Additive server change — a new `team_inspection_robots()` helper feeds two new always-present payload keys (`home/away_inspection_robots`), leaving the existing team-level `_inspection_status`/`_inspection_notes` keys untouched for compat. The Flutter client parses the new keys into an `InspectionRobot` list and renders per-robot rows.

**Tech Stack:** Django (server, `uv run pytest`, `ruff`); Flutter/Dart (client, `flutter_test`; Flutter SDK unavailable locally → CI is the gate).

## Global Constraints

- **Additive / backward compatible:** keep `home/away_inspection_status` and `home/away_inspection_notes` exactly as they are; only add keys.
- **`status` vocabulary:** `ok` (PASS/CONDITIONAL), `failed` (FAIL), `missing` (no record today, or robot row not yet minted). `OK_RESULTS = {PASS, CONDITIONAL}` is the source of truth.
- **One entry per fielded robot** (`number <= robots_per_team`), ordered by robot number; `[]` for an unresolved side or a league with no `LeagueInspectionProfile`.
- **Current day** = `soccer.inspection.tournament_today(tournament)`.
- **Server repo/branch:** `rcj-scoreboard`, `feat/referee-inspection-status`. **Client repo/branch:** `soccer-referee-app`, `feat/inspection-status`.
- **Server verify:** `uv run pytest`, `uv run ruff check`, `uv run ruff format --check`. **Client:** written to conventions; CI (`pr-quality-gate`) runs `flutter analyze` + `flutter test`.
- Conventional Commits; no AI attribution.

---

### Task 1: Server — `team_inspection_robots` helper + payload keys

**Files:**
- Modify: `soccer/inspection.py` (add `team_inspection_robots`, after `team_inspection_status`)
- Modify: `soccer/api/views.py` (import; add `_team_inspection_robots`; add 2 keys to `_match_payload`)
- Test: `soccer/tests/test_api_match_detail.py` (new tests; reuse the existing `_inspection_match` / `_token` helpers)
- Modify: `docs/superpowers/specs/2026-06-17-referee-app-final-result-api-design.md` (document the keys)

**Interfaces:**
- Produces: `team_inspection_robots(team, date) -> list[dict]`, each dict `{"robot": int, "status": "ok"|"failed"|"missing", "note": str}`. Payload keys `home_inspection_robots` / `away_inspection_robots`.
- Consumes: existing `Inspection.OK_RESULTS`, `Inspection.Result`, `tournament_today`, the `_inspection_match(home_results, away_results, home_notes=None, away_notes=None)` test helper (already sizes `robots_per_team = max(len(home_results), len(away_results))` for the shared league).

- [ ] **Step 1: Write the failing tests**

Append to `soccer/tests/test_api_match_detail.py` (before `test_match_detail_without_token_is_401`):

```python
def test_match_detail_inspection_robots_status_and_note_per_robot(client):
    # robots_per_team = max(2, 2) = 2 for the shared league.
    _match, raw = _inspection_match(
        home_results=[Inspection.Result.CONDITIONAL, Inspection.Result.FAIL],
        away_results=[Inspection.Result.PASS, Inspection.Result.PASS],
        home_notes=["", "battery below spec"],
    )
    body = client.get(reverse("soccer_api:match_detail"), HTTP_AUTHORIZATION=f"Bearer {raw}").json()
    assert body["home_inspection_robots"] == [
        {"robot": 1, "status": "ok", "note": ""},
        {"robot": 2, "status": "failed", "note": "battery below spec"},
    ]
    assert body["away_inspection_robots"] == [
        {"robot": 1, "status": "ok", "note": ""},
        {"robot": 2, "status": "ok", "note": ""},
    ]


def test_match_detail_inspection_robots_missing_covers_uninspected_and_unminted(client):
    # robots_per_team = max(2, 1) = 2. Home robot 2 exists but is uninspected;
    # away robot 2 was never minted. Both must read "missing".
    _match, raw = _inspection_match(
        home_results=[Inspection.Result.PASS, None],
        away_results=[Inspection.Result.PASS],
    )
    body = client.get(reverse("soccer_api:match_detail"), HTTP_AUTHORIZATION=f"Bearer {raw}").json()
    assert body["home_inspection_robots"] == [
        {"robot": 1, "status": "ok", "note": ""},
        {"robot": 2, "status": "missing", "note": ""},
    ]
    assert body["away_inspection_robots"] == [
        {"robot": 1, "status": "ok", "note": ""},
        {"robot": 2, "status": "missing", "note": ""},
    ]


def test_match_detail_inspection_robots_reflect_current_day_only(client):
    _match, raw = _inspection_match(
        home_results=[Inspection.Result.PASS],
        away_results=[Inspection.Result.PASS],
        home_notes=["seen yesterday"],
    )
    match = Match.objects.get()
    home_robot = match.home_team.robots.get(number=1)
    today = tournament_today(match.stage.league.tournament)
    Inspection.objects.filter(robot=home_robot).update(inspection_date=today - dt.timedelta(days=1))
    body = client.get(reverse("soccer_api:match_detail"), HTTP_AUTHORIZATION=f"Bearer {raw}").json()
    assert body["home_inspection_robots"] == [{"robot": 1, "status": "missing", "note": ""}]
    assert body["away_inspection_robots"] == [{"robot": 1, "status": "ok", "note": ""}]


def test_match_detail_inspection_robots_empty_without_profile(client):
    _match, raw = _token()
    body = client.get(reverse("soccer_api:match_detail"), HTTP_AUTHORIZATION=f"Bearer {raw}").json()
    assert body["home_inspection_robots"] == []
    assert body["away_inspection_robots"] == []
```

Also add two assertions to the existing `test_match_detail_inspection_status_missing_for_unresolved_side` (the unresolved-side test), just after its existing `away_inspection_notes` assertion:

```python
    assert body["home_inspection_robots"] == []
    assert body["away_inspection_robots"] == [{"robot": 1, "status": "ok", "note": ""}]
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest soccer/tests/test_api_match_detail.py -q -k "inspection_robots or unresolved_side"`
Expected: FAIL with `KeyError: 'home_inspection_robots'`.

- [ ] **Step 3: Add the `team_inspection_robots` helper**

In `soccer/inspection.py`, immediately after `team_inspection_status` (end of file):

```python
def team_inspection_robots(team, date) -> list:
    """Per-robot inspection status + note for ``team`` on ``date``.

    Returns one ``{"robot": <number>, "status": ..., "note": ...}`` dict per
    fielded robot number ``1..robots_per_team``, ordered by number:

      status "ok"      — the robot has a PASS/CONDITIONAL record on ``date``
      status "failed"  — the robot has a FAIL record on ``date``
      status "missing" — the robot has no record on ``date`` (or no Robot row yet)

    ``note`` is the robot's ``Inspection.notes`` for ``date`` (``""`` when none).
    A team whose league has no LeagueInspectionProfile returns ``[]`` — there is
    nothing to inspect. Surplus robots (number > robots_per_team) are excluded,
    matching :func:`team_inspection_status`.
    """
    from soccer.models import Inspection

    profile = getattr(team.league, "inspection_profile", None)
    if profile is None:
        return []
    # (robot, inspection_date) is unique, so at most one record per robot number.
    records = {
        number: (result, notes)
        for number, result, notes in Inspection.objects.filter(
            robot__team=team,
            robot__number__lte=profile.robots_per_team,
            inspection_date=date,
        ).values_list("robot__number", "result", "notes")
    }
    robots = []
    for number in range(1, profile.robots_per_team + 1):
        record = records.get(number)
        if record is None:
            robots.append({"robot": number, "status": "missing", "note": ""})
            continue
        result, notes = record
        status = "ok" if result in Inspection.OK_RESULTS else "failed"
        robots.append({"robot": number, "status": status, "note": notes or ""})
    return robots
```

- [ ] **Step 4: Add the view wrapper, import, and payload keys**

In `soccer/api/views.py`, change the inspection import:

```python
from soccer.inspection import (
    team_inspection_notes,
    team_inspection_robots,
    team_inspection_status,
    tournament_today,
)
```

Add the wrapper after `_team_inspection_notes`:

```python
def _team_inspection_robots(team, date):
    """Per-robot inspection status + note for ``team``'s fielded robots (#112).

    Passes through :func:`soccer.inspection.team_inspection_robots`; each entry is
    ``{"robot": <number>, "status": "ok"|"failed"|"missing", "note": <text>}`` for
    a fielded robot, ordered by number. An unresolved placeholder side
    (``team is None``) has no robots, so it reports ``[]`` — the key is always a
    list, so the referee app parses it unconditionally.
    """
    if team is None:
        return []
    return team_inspection_robots(team, date)
```

In `_match_payload`, add the two keys right after `away_inspection_notes`:

```python
        "home_inspection_robots": _team_inspection_robots(
            match.home_team if match.home_team_id else None, today
        ),
        "away_inspection_robots": _team_inspection_robots(
            match.away_team if match.away_team_id else None, today
        ),
```

- [ ] **Step 5: Run the tests to verify they pass**

Run: `uv run pytest soccer/tests/test_api_match_detail.py -q`
Expected: PASS (all match-detail tests, including the 5 new/updated assertions).

- [ ] **Step 6: Document the keys in the API design spec**

In `docs/superpowers/specs/2026-06-17-referee-app-final-result-api-design.md`, after the `home_inspection_notes`/`away_inspection_notes` bullet, add:

```markdown
  - `home_inspection_robots`/`away_inspection_robots` (#112) — per-**robot**
    inspection for the current competition day: a list of `{"robot": <number>,
    "status": "ok"|"failed"|"missing", "note": <text>}`, one entry per fielded
    robot (`number <= robots_per_team`) ordered by number. `status` uses the same
    vocabulary as `_inspection_status`; a not-yet-minted robot reads `"missing"`.
    `note` folds in the per-robot comment (`""` when none). `[]` for an
    unresolved side or a non-inspecting league. The team-level `_inspection_status`
    / `_inspection_notes` keys are retained unchanged for existing consumers. See
    `team_inspection_robots` / `_team_inspection_robots`.
```

- [ ] **Step 7: Lint, format, full suite**

Run: `uv run ruff check soccer/inspection.py soccer/api/views.py soccer/tests/test_api_match_detail.py && uv run ruff format soccer/inspection.py soccer/api/views.py soccer/tests/test_api_match_detail.py && uv run pytest soccer/tests/test_api_match_detail.py -q`
Expected: ruff clean; tests PASS.

- [ ] **Step 8: Commit**

```bash
git add soccer/inspection.py soccer/api/views.py soccer/tests/test_api_match_detail.py docs/superpowers/specs/2026-06-17-referee-app-final-result-api-design.md
git commit -F - <<'EOF'
feat(api): expose per-team inspection status per robot in the match payload

The referee payload reported inspection only as a team aggregate that
requires every fielded robot to pass, but a team can play with one
cleared robot, so the referee needs each robot's own result. This adds
per-robot status + notes while keeping the team-level keys for compat.

- Add soccer.inspection.team_inspection_robots(team, date): one
  {robot, status, note} per fielded robot (number <= robots_per_team),
  ordered by number; not-yet-minted robot reads "missing"
- Add _team_inspection_robots wrapper + home/away_inspection_robots keys
  in _match_payload; keep _inspection_status/_inspection_notes unchanged
- Cover status/note per robot, uninspected + unminted "missing",
  current-day-only, unresolved side, and no-profile; document the keys
EOF
```

---

### Task 2: Client — `InspectionRobot` model + parsing

**Files:**
- Modify: `lib/models/scoreboard_result.dart` (add `InspectionRobot` + `_inspectionRobotsFromJson`; add 2 fields to `ScoreboardMatchConfig`)
- Test: `test/scoreboard_result_test.dart` (fixture keys + parsing/round-trip tests)

**Interfaces:**
- Consumes: existing `_inspectionStatusFromJson`, `InspectionStatus`.
- Produces: `InspectionRobot { int robot; InspectionStatus status; String note }` (with `fromJson`/`toJson`/`==`/`hashCode`); `ScoreboardMatchConfig.homeInspectionRobots` / `.awayInspectionRobots` (`List<InspectionRobot>`).

- [ ] **Step 1: Write the failing tests**

In `test/scoreboard_result_test.dart`, add the new keys to the shared `_matchJson` fixture (after `away_inspection_notes`):

```dart
      'home_inspection_robots': const [],
      'away_inspection_robots': const [],
```

Then add tests inside the `'ScoreboardMatchConfig parsing'` group:

```dart
    test('parses inspection robots (status + note per robot)', () {
      final config = ScoreboardMatchConfig.fromJson({
        ..._matchJson(),
        'home_inspection_robots': const [
          {'robot': 1, 'status': 'ok', 'note': ''},
          {'robot': 2, 'status': 'failed', 'note': 'battery below spec'},
        ],
        'away_inspection_robots': const [
          {'robot': 1, 'status': 'missing', 'note': ''},
        ],
      });

      expect(config.homeInspectionRobots, const [
        InspectionRobot(robot: 1, status: InspectionStatus.ok, note: ''),
        InspectionRobot(
            robot: 2, status: InspectionStatus.failed, note: 'battery below spec'),
      ]);
      expect(config.awayInspectionRobots, const [
        InspectionRobot(robot: 1, status: InspectionStatus.missing, note: ''),
      ]);
    });

    test('inspection robots parsing is total (drops malformed/invalid robot)', () {
      final config = ScoreboardMatchConfig.fromJson({
        ..._matchJson(),
        'home_inspection_robots': const [
          {'robot': 1, 'status': 'ok', 'note': ''},
          {'robot': 'x', 'status': 'ok', 'note': 'bad id'},
          {'robot': 0, 'status': 'ok', 'note': 'zero'},
          'not-a-map',
        ],
        'away_inspection_robots': 'not-a-list',
      });
      expect(config.homeInspectionRobots,
          const [InspectionRobot(robot: 1, status: InspectionStatus.ok, note: '')]);
      expect(config.awayInspectionRobots, isEmpty);
    });

    test('inspection robots survive a toJson/fromJson round-trip', () {
      final original = ScoreboardMatchConfig.fromJson({
        ..._matchJson(),
        'home_inspection_robots': const [
          {'robot': 2, 'status': 'failed', 'note': 'loose wiring'},
        ],
      });
      final restored = ScoreboardMatchConfig.fromJson(
        jsonDecode(jsonEncode(original.toJson())) as Map<String, dynamic>,
      );
      expect(restored.homeInspectionRobots, const [
        InspectionRobot(
            robot: 2, status: InspectionStatus.failed, note: 'loose wiring'),
      ]);
    });

    test('inspection robots are not part of the load signature', () {
      final base = ScoreboardMatchConfig.fromJson(_matchJson());
      final flipped = base.copyWith(homeInspectionRobots: const [
        InspectionRobot(robot: 1, status: InspectionStatus.failed, note: 'x'),
      ]);
      expect(flipped.signature, base.signature);
    });
```

- [ ] **Step 2: (Cannot run locally — Flutter SDK absent.)**

Note in the task record that the failing-test run and all client test runs happen in CI (`pr-quality-gate`: `flutter analyze` + `flutter test`). Do not block on a local run.

- [ ] **Step 3: Add the `InspectionRobot` class + parser**

In `lib/models/scoreboard_result.dart`, after the `InspectionNote` class / `_inspectionNotesFromJson` function:

```dart
/// One fielded robot's soft inspection result for the current competition day
/// (rcj-scoreboard #112): its [status] and free-text [note]. [robot] is the
/// robot number.
class InspectionRobot {
  final int robot;
  final InspectionStatus status;
  final String note;

  const InspectionRobot({
    required this.robot,
    required this.status,
    required this.note,
  });

  factory InspectionRobot.fromJson(Map<String, dynamic> json) => InspectionRobot(
        robot: int.tryParse(json['robot']?.toString() ?? '') ?? 0,
        status: _inspectionStatusFromJson(json['status']),
        note: (json['note']?.toString() ?? '').trim(),
      );

  Map<String, dynamic> toJson() =>
      {'robot': robot, 'status': status.name, 'note': note};

  @override
  bool operator ==(Object other) =>
      other is InspectionRobot &&
      other.robot == robot &&
      other.status == status &&
      other.note == note;

  @override
  int get hashCode => Object.hash(robot, status, note);
}

/// Parses the `*_inspection_robots` array, dropping non-map entries and any
/// entry with an invalid/non-positive robot number so the UI is never fed a
/// malformed row (this keeps a bad note from breaking the whole match load).
List<InspectionRobot> _inspectionRobotsFromJson(dynamic value) {
  if (value is! List) return const [];
  return value
      .whereType<Map>()
      .map((m) => InspectionRobot.fromJson(Map<String, dynamic>.from(m)))
      .where((r) => r.robot > 0)
      .toList(growable: false);
}
```

- [ ] **Step 4: Add the fields to `ScoreboardMatchConfig`**

Add the field declarations (after `awayInspectionNotes`):

```dart
  final List<InspectionRobot> homeInspectionRobots;
  final List<InspectionRobot> awayInspectionRobots;
```

Add to the constructor (after the `awayInspectionNotes` default):

```dart
    this.homeInspectionRobots = const [],
    this.awayInspectionRobots = const [],
```

Add to `copyWith`'s parameter list and body (after the `awayInspectionNotes` lines):

```dart
    List<InspectionRobot>? homeInspectionRobots,
    List<InspectionRobot>? awayInspectionRobots,
```
```dart
      homeInspectionRobots: homeInspectionRobots ?? this.homeInspectionRobots,
      awayInspectionRobots: awayInspectionRobots ?? this.awayInspectionRobots,
```

Add to `fromJson`'s returned constructor call (after `awayInspectionNotes`):

```dart
      homeInspectionRobots: _inspectionRobotsFromJson(json['home_inspection_robots']),
      awayInspectionRobots: _inspectionRobotsFromJson(json['away_inspection_robots']),
```

Add to `toJson` (after `away_inspection_notes`):

```dart
        'home_inspection_robots':
            homeInspectionRobots.map((r) => r.toJson()).toList(),
        'away_inspection_robots':
            awayInspectionRobots.map((r) => r.toJson()).toList(),
```

Do **not** add them to `signature` (cosmetic — must not re-fire confirm-on-load).

- [ ] **Step 5: Commit**

```bash
git add lib/models/scoreboard_result.dart test/scoreboard_result_test.dart
git commit -F - <<'EOF'
feat(model): parse per-robot inspection from the match payload

The scoreboard now sends home/away_inspection_robots (per-robot status +
note). Parse them into a new InspectionRobot list so the UI can show each
robot individually instead of one team badge.

- Add InspectionRobot value class + total _inspectionRobotsFromJson
  (drops malformed / non-positive robot entries)
- Thread homeInspectionRobots/awayInspectionRobots through the
  constructor (defaulted), copyWith, fromJson, toJson; keep out of
  signature. Keep team-level fields parsed for compat
- Cover parsing, malformed-entry dropping, round-trip, signature stability
EOF
```

---

### Task 3: Client — per-robot rows in the "Load match?" dialog

**Files:**
- Create: `lib/widgets/inspection_robot_list.dart`
- Modify: `lib/screens/home.dart` (import; replace the per-team badge Wrap + old notes section with per-side name + `InspectionRobotList`)
- Test: `test/inspection_robot_list_test.dart`

**Interfaces:**
- Consumes: `InspectionRobot`, `InspectionStatus` (Task 2); existing `InspectionStatusBadge`.
- Produces: `InspectionRobotList({required List<InspectionRobot> robots})`.

- [ ] **Step 1: Write the failing widget test**

Create `test/inspection_robot_list_test.dart`:

```dart
// test/inspection_robot_list_test.dart
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:rcj_scoreboard/models/scoreboard_result.dart';
import 'package:rcj_scoreboard/widgets/inspection_robot_list.dart';

void main() {
  Widget wrap(Widget child) => MaterialApp(home: Scaffold(body: child));

  testWidgets('renders one row per robot with status and note', (tester) async {
    await tester.pumpWidget(wrap(const InspectionRobotList(robots: [
      InspectionRobot(robot: 1, status: InspectionStatus.ok, note: ''),
      InspectionRobot(
          robot: 2, status: InspectionStatus.failed, note: 'battery below spec'),
    ])));
    expect(find.text('Robot 1'), findsOneWidget);
    expect(find.text('Robot 2'), findsOneWidget);
    expect(find.text('cleared'), findsOneWidget); // ok badge
    expect(find.text('failed'), findsOneWidget); // failed badge
    expect(find.textContaining('battery below spec'), findsOneWidget);
  });

  testWidgets('missing robot renders a neutral dash, no note text', (tester) async {
    await tester.pumpWidget(wrap(const InspectionRobotList(robots: [
      InspectionRobot(robot: 1, status: InspectionStatus.missing, note: ''),
    ])));
    expect(find.text('Robot 1'), findsOneWidget);
    expect(find.text('—'), findsOneWidget);
    expect(find.text('cleared'), findsNothing);
    expect(find.text('failed'), findsNothing);
  });

  testWidgets('empty list renders nothing', (tester) async {
    await tester.pumpWidget(wrap(const InspectionRobotList(robots: [])));
    expect(find.byType(Row), findsNothing);
  });
}
```

- [ ] **Step 2: (Runs in CI — no local Flutter.)** Record that this test is verified by `pr-quality-gate`.

- [ ] **Step 3: Create the `InspectionRobotList` widget**

Create `lib/widgets/inspection_robot_list.dart`:

```dart
import 'package:flutter/material.dart';

import 'package:rcj_scoreboard/models/scoreboard_result.dart';
import 'package:rcj_scoreboard/widgets/inspection_status_badge.dart';

/// A compact per-robot inspection list: one row per [InspectionRobot] showing
/// "Robot N", its status badge (green cleared / red failed / neutral grey dash
/// for missing/unknown), and its note when present. Informational only.
///
/// Renders nothing for an empty list (an unresolved side or a non-inspecting
/// league), so callers can drop it in unconditionally.
class InspectionRobotList extends StatelessWidget {
  final List<InspectionRobot> robots;

  const InspectionRobotList({super.key, required this.robots});

  @override
  Widget build(BuildContext context) {
    if (robots.isEmpty) return const SizedBox.shrink();
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      mainAxisSize: MainAxisSize.min,
      children: [
        for (final r in robots)
          Padding(
            padding: const EdgeInsets.only(top: 2, left: 8),
            child: Row(
              mainAxisSize: MainAxisSize.min,
              children: [
                Text(
                  'Robot ${r.robot}',
                  style: const TextStyle(color: Colors.white70, fontSize: 13),
                ),
                const SizedBox(width: 6),
                InspectionStatusBadge(status: r.status),
                if (r.note.isNotEmpty) ...[
                  const SizedBox(width: 6),
                  Flexible(
                    child: Text(
                      '· ${r.note}',
                      style: const TextStyle(color: Colors.white70, fontSize: 13),
                    ),
                  ),
                ],
              ],
            ),
          ),
      ],
    );
  }
}
```

- [ ] **Step 4: Wire it into the "Load match?" dialog**

In `lib/screens/home.dart`, add the import (next to the other widget imports):

```dart
import 'package:rcj_scoreboard/widgets/inspection_robot_list.dart';
```

Replace the dialog content block added by PR #78 — the `Wrap` of team names + `InspectionStatusBadge`, **and** the per-side `inspection notes` `for` loop — with per-side name + robot list. That is, replace everything from the `Wrap(` down to the end of the inspection-notes `for (final side in [...]) ...[ ... ]` block with:

```dart
                    // Per-team, per-robot inspection (rcj-scoreboard #112): each
                    // fielded robot's own status + note. Row count follows the
                    // list (1v1 -> 1 row, 2v2 -> 2). Informational only.
                    Text(
                      config.homeTeamName,
                      style: const TextStyle(
                          color: Colors.white, fontWeight: FontWeight.w600),
                    ),
                    InspectionRobotList(robots: config.homeInspectionRobots),
                    const SizedBox(height: 6),
                    Text(
                      config.awayTeamName,
                      style: const TextStyle(
                          color: Colors.white, fontWeight: FontWeight.w600),
                    ),
                    InspectionRobotList(robots: config.awayInspectionRobots),
                    const SizedBox(height: 8),
                    for (final line in details)
                      Padding(
                        padding: const EdgeInsets.only(top: 4),
                        child: Text(
                          line,
                          style: TextStyle(
                            color: line.startsWith('⚠')
                                ? Colors.orangeAccent
                                : Colors.white70,
                            fontWeight: line.startsWith('⚠')
                                ? FontWeight.w600
                                : FontWeight.normal,
                          ),
                        ),
                      ),
```

(The `SingleChildScrollView`/`Column` wrapper and the `details`/actions that follow stay as they are. The old `InspectionStatusBadge` import in `home.dart` is now unused *there* — the badge is used inside `InspectionRobotList` — so remove the `inspection_status_badge.dart` import line from `home.dart` to keep `flutter analyze` clean.)

- [ ] **Step 5: Commit**

```bash
git add lib/widgets/inspection_robot_list.dart lib/screens/home.dart test/inspection_robot_list_test.dart
git commit -F - <<'EOF'
feat(match): show per-robot inspection rows in the Load dialog

Replace the single per-team inspection badge with a per-robot list so a
referee sees each fielded robot's status + note (a team can play with one
cleared robot). Row count follows the payload's per-robot list.

- Add InspectionRobotList widget (Robot N + status badge + note),
  reusing InspectionStatusBadge; renders nothing for an empty side
- Render home/away name + InspectionRobotList in the Load dialog;
  drop the old team badge and the separate notes block
- Widget test covers ok/failed rows, the neutral missing row, and empty
EOF
```

- [ ] **Step 6: Push and let CI verify (both repos)**

```bash
# server (from rcj-scoreboard)
git push origin feat/referee-inspection-status
# client (from soccer-referee-app)
git push origin feat/inspection-status
```
Then watch `gh pr checks 116` (rcj-scoreboard) and `gh pr checks 78` (soccer-referee-app) to green. The client's `flutter analyze` + `flutter test` is the real gate for Tasks 2–3.

---

## Self-Review

**Spec coverage:**
- §3 API shape → Task 1 (keys, per-fielded-robot, ordering, `missing`, `[]`, note fold, legacy keys kept). ✓
- §4 server helper/wrapper/tests/spec-doc → Task 1 steps 3/4/6 + tests. ✓
- §5 client `InspectionRobot` + fields + fromJson/toJson/signature-exclusion → Task 2. ✓
- §5 Load dialog per-robot rows, drop team badge, keep old fields parsed → Task 3 + Task 2 (fields retained). ✓
- §5 client tests → Task 2 + Task 3. ✓
- §6 verify commands → Task 1 step 7, Task 3 step 6. ✓
- §7 unminted-robot `missing`, malformed-client-parse → Task 1 test 2, Task 2 test 2. ✓
- Loaded-match team view is explicitly a **follow-up** (not in this plan) — matches spec §5. ✓

**Placeholder scan:** none — every step has concrete code/commands.

**Type consistency:** `team_inspection_robots(team, date) -> list[dict]` keys `robot`/`status`/`note` match the client `InspectionRobot` fields (`robot`/`status`/`note`) and the payload keys `home/away_inspection_robots` are identical server↔client. `InspectionStatus`/`InspectionStatusBadge` reused unchanged. `_inspectionRobotsFromJson` name used consistently in Task 2 steps 3–4.
