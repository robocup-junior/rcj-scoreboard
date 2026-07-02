# Actual module reconciliation design

**Issue:** #72 (`POST /api/v1/soccer/match/result` write-back for actual fielded module MACs)
**Client counterpart:** `robocup-junior/soccer-referee-app` PR #91
**Related server feature:** #70 (`home_module_macs` / `away_module_macs` in `GET /api/v1/soccer/match`)

## 1. Purpose

The referee app already receives the scoreboard's per-team comm-module MACs before a match. During the match, a robot's module can fail and the referee can re-pair a spare with a different BLE MAC. At full-time, the app knows the modules actually fielded, but today the scoreboard result POST carries only score data, so `soccer.Module.mac_address` can drift from reality.

This design extends the final-result POST with the app's submit-time module report and reconciles safe, mapped MAC changes back into the existing `Module` rows. Reconciliation is deliberately secondary to the score write: bad, stale, ambiguous, or conflicting module data must never reject or alter a valid result submission.

## 2. Locked decisions

- **Payload shape follows PR #91 exactly.** The optional key is `actual_modules` with `home` and `away` arrays of `{robot, mac, connected}` rows.
- **Absence means no report.** If `actual_modules` is omitted, the request behaves byte-for-byte like today's result submission for hashing and replay.
- **Malformed module reports are non-fatal.** Score fields remain strictly validated. Any malformed `actual_modules` object, side list, or row is treated as unusable module data, skipped, and logged; it never returns `422` by itself because the app treats `422` as terminal and would drop the referee's score.
- **Guarded auto-apply.** The server updates an existing assigned comm module only when the report maps unambiguously to a fielded robot and no newer accepted result for that team makes the report stale.
- **No host-review queue in this issue.** A pending-review workflow would need a model, migration, host UI, lifecycle, duplicate handling, and permissions. This issue stays focused on interop with the app payload.
- **Every reconciliation decision is logged.** Logs are the audit trail for applied and skipped rows: match, team, robot, old MAC, reported MAC, and reason.

## 3. API contract

`POST /api/v1/soccer/match/result` keeps the current score contract:

```json
{
  "home_goals": 2,
  "away_goals": 1,
  "version": 7,
  "idempotency_key": "stable-key",
  "comment": "",
  "home_confirmed": true,
  "away_confirmed": true
}
```

It also accepts optional module data:

```json
{
  "actual_modules": {
    "home": [
      {"robot": 1, "mac": "AA:BB:CC:DD:EE:01", "connected": true},
      {"robot": 2, "mac": "", "connected": false}
    ],
    "away": [
      {"robot": 1, "mac": "AA:BB:CC:DD:EE:02", "connected": true}
    ]
  }
}
```

Row semantics:

- `robot` is the 1-based slot number, matching the `home_module_macs` / `away_module_macs` GET arrays.
- `mac` is uppercase colon-separated from the app, or `""` for a never-paired slot. The server still normalizes before comparing.
- `connected` is the app's live BLE state at submit time. The first implementation stores no connection state; it is logged for traceability and future policy.
- Disabled slots are omitted by the app.

Server parsing is tolerant:

- `actual_modules` omitted: no report.
- `actual_modules` not an object: skip the whole report and log `skipped_malformed_report`.
- `home` or `away` missing: treat that side as `[]`.
- `home` or `away` present but not an array: skip that side and log `skipped_malformed_side`.
- Row not an object, `robot` not an integer, `mac` not a string, or `connected` not a bool: skip that row and log `skipped_malformed_row`.

Only score/comment/confirmation/idempotency validation can return `422`.

## 4. Idempotency and hashes

The request hash remains byte-identical to today's `_request_hash()` when `actual_modules` is absent. That preserves replay compatibility for all existing clients and already-recorded submissions.

When `actual_modules` is present and parseable enough to normalize rows, the new hash includes a canonical `actual_modules` value:

```json
{
  "home_goals": 2,
  "away_goals": 1,
  "comment": "",
  "home_confirmed": true,
  "away_confirmed": true,
  "actual_modules": {
    "home": [{"robot": 1, "mac": "AA:BB:CC:DD:EE:01", "connected": true}],
    "away": []
  }
}
```

Canonicalization rules:

- Side keys are always `home` and `away` when the module key participates in the hash.
- Rows are kept in request order after dropping malformed rows.
- MACs are stripped and normalized with the existing `normalize_mac` helper when possible.
- Empty MACs remain `""`.
- A malformed side contributes `[]` for hashing because it has no usable rows.

A same-key retry with different module data is therefore `409 idempotency_key_reused`. A same-key replay where `actual_modules` is absent keeps using the existing hash behavior.

## 5. Reconciliation timing

Reconciliation runs only after an accepted result write has been recorded or recovered:

1. Normal CAS success path after `_record()` creates the `ResultSubmission`.
2. Recognized committed-but-unrecorded write path after `_record()` backfills the `ResultSubmission`.

Reconciliation does not run for:

- malformed score payloads
- stale version conflicts
- terminal conflicts
- consumed-token refusals
- replay served from an existing `ResultSubmission`
- module reports with no usable rows

The API response remains the existing success body. Reconciliation success or failure is not surfaced to the app.

## 6. Stale-report guard

The app persists submit-time state in its retry outbox. A delayed retry from an earlier match can arrive after a later match has already reported newer module reality for the same team. Acceptance order cannot detect this: the delayed retry creates the newest `ResultSubmission` row even though its module report is stale. To avoid silently reverting a newer MAC, the server skips auto-apply for a side when a later match for that team already has any accepted referee-app result submission.

For each side's team:

- Current match = the match being submitted by this POST.
- Later team submission = any `ResultSubmission` whose token's match includes the same team and whose match is later than the current match in play order.
- Play order uses `Match.scheduled_start` when both matches have it. If either match lacks `scheduled_start`, fall back to deterministic fixture ordering within the tournament: stage order, then match primary key. This fallback is conservative and stable; it exists only for incomplete schedules.
- If a later team submission exists, skip all rows for that side and log `skipped_stale_report`.

This guard keys off match order, not result-arrival order. The existence of a later-match submission means newer module reality was already reported, so the earlier match's persisted submit-time report must not overwrite it.

## 7. Row reconciliation rules

For each usable row in a non-stale side:

1. Resolve the team from the side: `home` → `match.home_team`, `away` → `match.away_team`.
2. Require an inspection profile on the league. Without a profile, log `skipped_no_profile`.
3. Require `1 <= robot <= profile.robots_per_team`. Otherwise log `skipped_unfielded_robot`.
4. Require a `Robot` row for `(team, number)`. Otherwise log `skipped_missing_robot`.
5. If `mac == ""`, log `skipped_empty_mac` and do not clear existing module data.
6. Normalize `mac`. If invalid, log `skipped_invalid_mac`.
7. Query assigned comm modules for the robot: `Module.objects.filter(robot=robot, module_type="comm")`.
8. If there is not exactly one assigned comm module, log `skipped_no_module` or `skipped_ambiguous_module`.
9. If the existing module MAC equals the reported MAC, log `skipped_unchanged`.
10. If another module in the same tournament already uses the reported MAC, log `skipped_duplicate_mac`.
11. Otherwise set `module.mac_address = reported_mac` and call `module.save(update_fields=["mac_address", "updated_at"])` so existing normalization, validation, and tournament/robot invariants stay authoritative.
12. If save raises `ValidationError` or `IntegrityError`, catch it, log `skipped_save_error`, and continue.
13. On success, log `applied` with old and new MAC.

Each row is independent. One bad row never blocks another row and never affects the score write.

## 8. Code structure

Expected changes:

- `soccer/api/views.py`
  - extend `_request_hash()` to accept optional canonical actual-module data and omit the key entirely when no report was present
  - add tolerant parser helpers for `actual_modules`
  - make `_record()` return the stored `ResultSubmission` row along with status/body, or add a sibling helper that retrieves the row after recording
  - add reconciliation helpers near `_team_module_macs()` / `MatchResultAPIView`
  - call reconciliation only after accepted new/recovered submissions
- `soccer/tests/test_api_match_result.py`
  - add result POST tests for parsing, hashing, reconciliation, stale guard, and non-fatal skip behavior

No migration is needed.

## 9. Test requirements

Use TDD for implementation. Required focused tests:

1. A result with changed `actual_modules.home[0].mac` updates the existing assigned home robot comm module after the score commits.
2. Omitted `actual_modules` keeps current request-hash behavior and legacy result submission behavior.
3. Same `idempotency_key` with different present `actual_modules` returns `409 idempotency_key_reused`.
4. Existing replay served from `ResultSubmission` does not run reconciliation again.
5. Empty MAC does not clear an existing module MAC.
6. Malformed `actual_modules` still commits the score and leaves modules unchanged.
7. Duplicate reported MAC is skipped, logged, and score still commits.
8. A side with an already-recorded `ResultSubmission` for a later-played match is skipped as stale and does not overwrite the current module MAC.
9. Missing inspection profile, unfielded robot number, missing robot row, no assigned comm module, and multiple assigned comm modules are skipped without failing the result.

Focused verification command:

```bash
pytest soccer/tests/test_api_match_result.py -q
```

## 10. Non-goals

- No host-review queue or reconciliation UI.
- No schema change to store `connected`.
- No score-response shape change.
- No change to the GET `home_module_macs` / `away_module_macs` shape.
- No reconciliation for non-referee form submissions.
