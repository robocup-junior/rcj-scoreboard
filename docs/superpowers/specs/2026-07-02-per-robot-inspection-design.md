# Per-robot inspection status in the referee match payload — design

**Issues:** #112 (expose inspection to the referee app), extends #116
(per-team status) and #117 (per-robot notes)
**Reference:** [Mato's proposal on #112](https://github.com/robocup-junior/rcj-scoreboard/issues/112#issuecomment-4857330295)
**Repos:** `rcj-scoreboard` (server, this spec) + `soccer-referee-app` (client)

## 1. Problem

The referee match payload currently reports inspection at **team granularity**:
`home_inspection_status` / `away_inspection_status` collapse a side to a single
`"ok"`/`"failed"`/`"missing"`, where `"ok"` requires **every** fielded robot to
have passed today (`soccer.inspection.team_inspection_status`). Per-robot notes
exist (`home_inspection_notes` / `away_inspection_notes`, #117) but note-absence
is ambiguous — it can't distinguish *passed cleanly* from *not fielded* from
*not inspected* — so the client cannot reconstruct per-robot status from what it
has.

That aggregate is the wrong abstraction for the referee. A team can legitimately
take the field with only one cleared robot; the all-must-pass roll-up marks such
a team `failed`/`missing` even though it is fine to play. The referee needs to
see **each fielded robot's own inspection result** — a ✓/✗ and its comment —
not one team-wide verdict.

## 2. Goals / non-goals

**Goals**
- Expose per-robot inspection status + comment for the current competition day,
  one entry per fielded robot, in the match payload.
- Keep existing consumers working: the `_inspection_status` / `_inspection_notes`
  keys stay, unchanged (#112's "existing consumers remain compatible").
- Upgrade the referee app's "Load match?" dialog to show per-robot rows instead
  of a single team badge.

**Non-goals**
- No DB/model changes; inspection records already exist per robot per day
  (`soccer.models.Inspection`, unique on `(robot, inspection_date)`).
- No change to the team-level semantics of `team_inspection_status`.
- The loaded-match per-team view in the app (module/settings panel) is a
  **follow-up**, not part of the first client PR.

## 3. API change (additive)

Two always-present keys on `GET /api/v1/soccer/match/`, consistent with the
existing per-side `_status` / `_notes` / `_module_macs` pattern:

```jsonc
"home_inspection_robots": [
  { "robot": 1, "status": "ok",      "note": "" },
  { "robot": 2, "status": "failed",  "note": "battery below spec" }
],
"away_inspection_robots": [
  { "robot": 1, "status": "missing", "note": "" }
]
```

- **One entry per fielded robot** (`number <= robots_per_team`), ordered by robot
  number — the app drives its row count straight from this (1v1 → 1 row,
  2v2 → 2).
- `status` ∈ `ok` (a PASS/CONDITIONAL record today) / `failed` (a FAIL record
  today) / `missing` (no record today, or the Robot row is not yet minted). Same
  vocabulary as #116, and `OK_RESULTS = {PASS, CONDITIONAL}` is the single source
  of truth for "cleared".
- `note` = that robot's `Inspection.notes` for the current day, `""` when none
  (folds in #117's data, keyed per robot).
- `[]` for an unresolved placeholder side (`home_team`/`away_team` is `None`) or a
  league with no `LeagueInspectionProfile`.
- **Unchanged:** `home/away_inspection_status` and `home/away_inspection_notes`
  remain exactly as today.

"Current competition day" is `soccer.inspection.tournament_today(tournament)` —
the same day the existing status/notes keys use.

## 4. Server implementation (`rcj-scoreboard`, branch `feat/referee-inspection-status`)

- **`soccer/inspection.py` — `team_inspection_robots(team, date) -> list[dict]`**
  - `profile = getattr(team.league, "inspection_profile", None)`; `None` → `[]`.
  - Fetch the team's robots (`number <= robots_per_team`) and today's inspection
    rows in a small, bounded number of queries (mirrors the batch pattern in
    `team_inspection_statuses`); `(robot, inspection_date)` is unique, so at most
    one record per robot.
  - Emit one dict **per robot number `1..robots_per_team`** (so a not-yet-minted
    robot still appears as `missing`, matching how `team_inspection_statuses`
    treats missing rows), ordered by number:
    - `status` = `ok` if the record's result ∈ `OK_RESULTS`, `failed` if a record
      exists but isn't OK, `missing` if there is no record / no Robot row.
    - `note` = the record's `notes` (`""` when absent or empty).
- **`soccer/api/views.py` — `_team_inspection_robots(team, date)`** wrapper
  mirroring `_team_inspection_status`: `team is None` → `[]`, else delegate. Add
  `home_inspection_robots` / `away_inspection_robots` to `_match_payload`
  alongside the existing inspection keys.
- **Tests** (`soccer/tests/test_api_match_detail.py`): per-robot ok/failed/missing
  mix; note folded onto the right robot; ordering by robot number; a not-yet-minted
  robot reads `missing`; current-day-only isolation; unresolved side → `[]`;
  no-profile league → `[]`; and that the legacy `_inspection_status`/`_inspection_notes`
  keys are unchanged.
- **Spec:** document the two keys in
  `docs/superpowers/specs/2026-06-17-referee-app-final-result-api-design.md`.

## 5. Client implementation (`soccer-referee-app`, branch `feat/inspection-status`)

- **`lib/models/scoreboard_result.dart`**
  - New `InspectionRobot { int robot; InspectionStatus status; String note }`
    value class with `fromJson`/`toJson` and `==`/`hashCode`. `fromJson` parses
    `robot` defensively (`int.tryParse` on the stringified value) and `status`
    via the existing `InspectionStatus` fallback; `_inspectionRobotsFromJson`
    drops entries with a non-positive/invalid `robot` (this absorbs the RAVF001
    finding from the PR #78 review — malformed entries can never throw or render
    "Robot 0").
  - Add `homeInspectionRobots` / `awayInspectionRobots`
    (`List<InspectionRobot>`) to `ScoreboardMatchConfig`, threaded through the
    constructor (defaulted `const []`), `copyWith`, `fromJson`, `toJson`, and
    **excluded from `signature`** (cosmetic, must not re-fire confirm-on-load).
  - Keep parsing the existing team-level `*_inspection_status` / `*_inspection_notes`
    fields (harmless / compat), but they no longer drive UI.
- **`lib/screens/home.dart` — "Load match?" dialog**
  - Replace the single `InspectionStatusBadge` beside each team name with a small
    **per-robot list**: one row per `InspectionRobot` — `Robot N` + a ✓ cleared /
    ✗ failed / neutral `—` (missing/unknown) badge + the note when present.
  - Reuse the badge's color/icon vocabulary (green/red/neutral-grey; missing and
    unknown stay neutral — never "blocked", per #116's contract). The existing
    `InspectionStatusBadge` is reused for each robot's status chip.
- **Tests**: `InspectionRobot` parsing (incl. malformed `robot`), round-trip,
  and the per-robot dialog rendering (ok/failed/missing rows + notes).
- **Follow-up (separate change):** surface the same per-robot status in the
  loaded-match per-team view (`buildTeamContainer` / `ModuleSettingsScreen`).

## 6. Testing & rollout

- Server: `uv run pytest soccer/tests/test_api_match_detail.py`, `ruff check`,
  `ruff format --check` — all green before push; CI `lint-and-test` on PR #116.
- Client: unit + widget tests via the app's `pr-quality-gate` CI
  (`flutter analyze` + `flutter test` + Android integration) — the Flutter SDK is
  not available locally, so CI is the gate.
- Both are additive and backward compatible: older app builds keep reading the
  team-level keys; the payload simply carries more.

## 7. Risks / edge cases

- **Not-yet-minted robots.** Robot rows are created lazily; emitting a row per
  `1..robots_per_team` (rather than per existing Robot row) means the referee
  sees a `missing` slot for a robot that has no row yet — consistent with
  `team_inspection_statuses`' existing "fewer rows than profile → missing" rule.
- **Query cost.** Two extra bounded queries per match-detail GET (robots +
  inspections for that match's two teams). This is a single-match, rate-limited
  (120/h) endpoint; acceptable, and consistent with the per-side pattern already
  used for status/macs.
- **Malformed payload on the client.** `InspectionRobot.fromJson` is total — a
  wrong-typed/absent `robot` is dropped, never crashing config parse.
