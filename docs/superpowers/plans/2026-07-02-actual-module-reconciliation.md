# Actual Module Reconciliation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Accept the referee app's optional `actual_modules` result payload and safely reconcile changed full-time comm-module MACs back into scoreboard `Module` rows.

**Architecture:** Keep score submission authoritative and reconciliation secondary. `soccer/api/views.py` parses `actual_modules` tolerantly, includes it in idempotency hashes only when the key is present, records successful submissions, and then runs guarded per-side reconciliation that skips stale, malformed, ambiguous, duplicate, or invalid rows while logging every decision.

**Tech Stack:** Django 6.0 class-based JSON view, Django ORM, pytest + factory_boy.

## Global Constraints

- Branch: `issue-72-actual-module-reconciliation`.
- Approved spec: `docs/superpowers/specs/2026-07-02-actual-module-reconciliation-design.md`.
- Use TDD: write each test first, verify it fails for the expected reason, then implement.
- Result score validation stays strict; malformed `actual_modules` must never return `422` by itself.
- Omitted `actual_modules` must preserve today's `_request_hash()` blob byte-for-byte.
- Reconciliation must never alter the success/error response body sent to the app.
- Reconciliation must never run for existing `ResultSubmission` replays.
- No migration, host-review queue, response-shape change, GET payload change, or `connected` storage.
- No AI attribution anywhere. Conventional Commit messages with explanatory bodies.

---

## File Structure

- **Modify** `soccer/api/views.py` — parser, hash extension, recording return shape, stale guard, reconciliation helpers, logging.
- **Modify** `soccer/tests/test_api_match_result.py` — focused result API tests for hashing, tolerant parsing, reconciliation, stale guard, replay behavior, and skip behavior.

Reference facts verified in the codebase:

- `MatchResultAPIView.post()` owns POST parsing and result submission in `soccer/api/views.py`.
- `_request_hash(home, away, comment, home_confirmed=False, away_confirmed=False)` currently hashes only score/comment/confirmation fields.
- `_legacy_request_hash(home, away, comment)` preserves pre-confirmation replay compatibility.
- `_team_module_macs(team)` already maps comm modules by fielded robot slot using `LeagueInspectionProfile.robots_per_team`.
- `Module.save()` normalizes and validates `mac_address` with `normalize_mac` and `MAC_PATTERN`.
- `Match` has `scheduled_start`, `sequence`, `stage`, `home_team`, and `away_team`.
- `Stage` has `order`.
- Test factories available: `MatchFactory`, `ModuleFactory`, `RobotFactory`, `LeagueInspectionProfileFactory`, `TournamentMembershipFactory`, `UserFactory`, `LeagueFactory`, `StageFactory`, `TeamFactory`.

---

### Task 1: Parse and hash `actual_modules`

**Files:**
- Modify: `soccer/api/views.py`
- Test: `soccer/tests/test_api_match_result.py`

**Interfaces:**
- Produces: `_parse_actual_modules(value, logger_context=None) -> tuple[bool, dict[str, list[dict]]]` where the boolean means the top-level key was present and the dict is `{"home": rows, "away": rows}`.
- Produces: `_request_hash(home, away, comment, home_confirmed=False, away_confirmed=False, actual_modules_present=False, actual_modules=None) -> str`.
- Consumed by later tasks: reconciliation receives the canonical parsed rows; idempotency receives the extended hash.

- [ ] **Step 1: Write failing parser/hash tests**

Add these imports to `soccer/tests/test_api_match_result.py`:

```python
from soccer.tests.factories import (
    LeagueInspectionProfileFactory,
    MatchFactory,
    ModuleFactory,
    RobotFactory,
)
```

Change the existing import line:

```python
from soccer.models import Match, MatchCapabilityToken, ResultSubmission
```

to:

```python
from soccer.models import Match, MatchCapabilityToken, Module, ResultSubmission
```

Add tests near the confirmation/hash tests:

```python
def test_request_hash_unchanged_when_actual_modules_absent():
    from soccer.api.views import _request_hash

    current = _request_hash(2, 1, "", False, False)
    explicit_absent = _request_hash(
        2,
        1,
        "",
        False,
        False,
        actual_modules_present=False,
        actual_modules={"home": [{"robot": 1, "mac": "AA:BB:CC:DD:EE:01", "connected": True}]},
    )
    assert explicit_absent == current


def test_same_key_different_actual_modules_is_409_reuse(client):
    match, _token, raw, _ = _setup()
    body = {
        "home_goals": 2,
        "away_goals": 1,
        "version": match.version,
        "idempotency_key": "k1",
        "actual_modules": {
            "home": [{"robot": 1, "mac": "AA:BB:CC:DD:EE:01", "connected": True}],
            "away": [],
        },
    }
    first = _post(client, raw, body)
    assert first.status_code == 200

    changed = body | {
        "actual_modules": {
            "home": [{"robot": 1, "mac": "AA:BB:CC:DD:EE:02", "connected": True}],
            "away": [],
        }
    }
    resp = _post(client, raw, changed)
    assert resp.status_code == 409
    assert resp.json()["reason"] == "idempotency_key_reused"


def test_malformed_actual_modules_does_not_reject_score(client):
    match, _token, raw, _ = _setup()
    resp = _post(
        client,
        raw,
        {
            "home_goals": 2,
            "away_goals": 1,
            "version": match.version,
            "idempotency_key": "k1",
            "actual_modules": {"home": [{"robot": "one", "mac": [], "connected": "yes"}]},
        },
    )
    assert resp.status_code == 200
    assert resp.json()["ok"] is True
    match.refresh_from_db()
    assert match.status == Match.Status.COMPLETED

def test_retry_of_pre_deploy_actual_modules_submission_replays(client):
    from soccer.api.views import _request_hash

    match, token, raw, _ = _setup()
    stored_hash = _request_hash(2, 1, "", False, False)
    stored_body = {
        "ok": True,
        "code": match.code,
        "home_goals": 2,
        "away_goals": 1,
        "home_points": 3,
        "away_points": 0,
        "home_confirmed": False,
        "away_confirmed": False,
        "version": match.version + 1,
        "propagation_failed": False,
    }
    ResultSubmission.objects.create(
        token=token,
        idempotency_key="k1",
        request_hash=stored_hash,
        response_status=200,
        response_body=stored_body,
    )

    resp = _post(
        client,
        raw,
        {
            "home_goals": 2,
            "away_goals": 1,
            "version": match.version,
            "idempotency_key": "k1",
            "actual_modules": {
                "home": [{"robot": 1, "mac": "AA:BB:CC:DD:EE:01", "connected": True}],
                "away": [],
            },
        },
    )
    assert resp.status_code == 200
    assert resp.json() == stored_body
    assert ResultSubmission.objects.filter(token=token, idempotency_key="k1").count() == 1
```
This test simulates app-first deployment: the old server recorded a request hash
that ignored `actual_modules`, then the app retried the same outbox item after
the new server learned to hash module data.

- [ ] **Step 2: Run tests to verify they fail**

Run:

```bash
pytest soccer/tests/test_api_match_result.py::test_request_hash_unchanged_when_actual_modules_absent soccer/tests/test_api_match_result.py::test_same_key_different_actual_modules_is_409_reuse soccer/tests/test_api_match_result.py::test_malformed_actual_modules_does_not_reject_score soccer/tests/test_api_match_result.py::test_retry_of_pre_deploy_actual_modules_submission_replays -q
```

Expected:

- First test errors with `_request_hash() got an unexpected keyword argument 'actual_modules_present'`.
- Second test fails because changed `actual_modules` is ignored and the replay returns `200`.
- Third test may pass before implementation; if it passes, keep it as a regression and rely on the first two RED tests for this task.
- Fourth test fails with `409 idempotency_key_reused` until the replay check accepts the stored modules-less hash.

- [ ] **Step 3: Implement parser and hash extension**

In `soccer/api/views.py`, add imports:

```python
import logging
from django.core.exceptions import ValidationError
from django.db.models import Q

from soccer.inspection import (
    normalize_mac,
    team_inspection_notes,
    team_inspection_robots,
    team_inspection_status,
    tournament_today,
)
from soccer.models import Match, MatchCapabilityToken, Module, ResultSubmission, Robot
```

Add a module logger below imports:

```python
logger = logging.getLogger(__name__)
```

Replace `_request_hash` with:

```python
def _request_hash(
    home,
    away,
    comment,
    home_confirmed=False,
    away_confirmed=False,
    actual_modules_present=False,
    actual_modules=None,
):
    payload = {
        "home_goals": home,
        "away_goals": away,
        "comment": comment,
        "home_confirmed": home_confirmed,
        "away_confirmed": away_confirmed,
    }
    if actual_modules_present:
        payload["actual_modules"] = actual_modules or {"home": [], "away": []}
    blob = json.dumps(payload, sort_keys=True)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()
```

Add helpers near `_legacy_request_hash`:

```python
def _canonical_actual_modules(raw):
    """Tolerantly parse PR #91 actual_modules.

    Returns (present, rows). Malformed module data is skipped rather than
    rejected so a client bug cannot make the referee app drop a valid score.
    """
    if raw is _MISSING:
        return False, {"home": [], "away": []}
    if not isinstance(raw, dict):
        logger.info("actual_modules reconciliation skipped", extra={"reason": "skipped_malformed_report"})
        return True, {"home": [], "away": []}

    parsed = {"home": [], "away": []}
    for side in ("home", "away"):
        rows = raw.get(side, [])
        if rows is None:
            rows = []
        if not isinstance(rows, list):
            logger.info(
                "actual_modules reconciliation skipped",
                extra={"reason": "skipped_malformed_side", "side": side},
            )
            continue
        for row in rows:
            if not isinstance(row, dict):
                logger.info(
                    "actual_modules reconciliation skipped",
                    extra={"reason": "skipped_malformed_row", "side": side},
                )
                continue
            robot = row.get("robot")
            mac = row.get("mac")
            connected = row.get("connected")
            if not isinstance(robot, int) or isinstance(robot, bool):
                logger.info(
                    "actual_modules reconciliation skipped",
                    extra={"reason": "skipped_malformed_row", "side": side},
                )
                continue
            if not isinstance(mac, str) or not isinstance(connected, bool):
                logger.info(
                    "actual_modules reconciliation skipped",
                    extra={"reason": "skipped_malformed_row", "side": side, "robot": robot},
                )
                continue
            clean_mac = mac.strip()
            if clean_mac:
                try:
                    clean_mac = normalize_mac(clean_mac)
                except (TypeError, ValueError, ValidationError):
                    # Keep the row so reconciliation can log skipped_invalid_mac
                    # with match/team context later.
                    clean_mac = mac.strip()
            parsed[side].append({"robot": robot, "mac": clean_mac, "connected": connected})
    return True, parsed
```

Define `_MISSING` above the helper:

```python
_MISSING = object()
```

In `MatchResultAPIView.post()`, before the `if errors:` block, parse modules without adding errors:

```python
actual_modules_present, actual_modules = _canonical_actual_modules(
    body["actual_modules"] if "actual_modules" in body else _MISSING
)
```

Change the request hash call:

```python
req_hash = _request_hash(
    home,
    away,
    comment,
    home_confirmed,
    away_confirmed,
    actual_modules_present=actual_modules_present,
    actual_modules=actual_modules,
)
```

Add a modules-less current hash for app-first deployment compatibility:

```python
req_hash_without_actual_modules = _request_hash(
    home,
    away,
    comment,
    home_confirmed,
    away_confirmed,
)
```

Change both `_is_replay(...)` call sites to accept the modules-less hash for
the same score/comment/confirmation payload:

```python
if not _is_replay(prior, req_hash, legacy_hash, confirmations_absent) and (
    not actual_modules_present or prior.request_hash != req_hash_without_actual_modules
):
    return JsonResponse({"ok": False, "reason": "idempotency_key_reused"}, status=409)
```

Keep `_legacy_request_hash()` unchanged. It still handles pre-confirmation rows;
`req_hash_without_actual_modules` handles rows recorded after confirmations but
before the server learned to hash `actual_modules`.

Leave `legacy_hash = _legacy_request_hash(home, away, comment)` unchanged.

- [ ] **Step 4: Run tests to verify Task 1 passes**

Run:

```bash
pytest soccer/tests/test_api_match_result.py::test_request_hash_unchanged_when_actual_modules_absent soccer/tests/test_api_match_result.py::test_same_key_different_actual_modules_is_409_reuse soccer/tests/test_api_match_result.py::test_malformed_actual_modules_does_not_reject_score soccer/tests/test_api_match_result.py::test_retry_of_pre_deploy_actual_modules_submission_replays -q
```

Expected: all selected tests pass.

- [ ] **Step 5: Commit Task 1**

```bash
git add soccer/api/views.py soccer/tests/test_api_match_result.py
git commit -F - <<'EOF'
feat: parse actual module reports

Previously result submission ignored module write-back data; this commit
adds tolerant parsing and idempotency hashing for the app payload.
Malformed module rows are skipped so score submission remains durable.

- Preserve the existing hash when `actual_modules` is absent
- Include canonical module rows in hashes when the key is present
- Add regression tests for malformed reports, key reuse, and app-first retry replay
EOF
```

---

### Task 2: Apply safe module reconciliation after accepted submissions

**Files:**
- Modify: `soccer/api/views.py`
- Test: `soccer/tests/test_api_match_result.py`

**Interfaces:**
- Consumes: `actual_modules_present, actual_modules` from Task 1.
- Produces: `_reconcile_actual_modules(match, submission, actual_modules) -> None`.
- Produces: `_reconcile_side_modules(match, submission, side, team, rows) -> None`.
- Produces: `_log_reconciliation(reason, match, side, team=None, robot=None, old_mac=None, new_mac=None, connected=None) -> None`.
- Changes: `_record(...)` returns `(status, body, submission)` instead of `(status, body)`.

- [ ] **Step 1: Write failing happy-path and empty-MAC tests**

Add tests:

```python
def _inspection_match_with_modules():
    tournament = TournamentFactory()
    league = LeagueFactory(tournament=tournament)
    LeagueInspectionProfileFactory(league=league, robots_per_team=2)
    stage = StageFactory(league=league)
    home = TeamFactory(league=league)
    away = TeamFactory(league=league)
    match = MatchFactory(stage=stage, home_team=home, away_team=away, status=Match.Status.SCHEDULED)
    home_robot = RobotFactory(team=home, number=1)
    away_robot = RobotFactory(team=away, number=1)
    home_module = ModuleFactory(
        tournament=tournament,
        robot=home_robot,
        mac_address="AA:BB:CC:DD:EE:01",
    )
    away_module = ModuleFactory(
        tournament=tournament,
        robot=away_robot,
        mac_address="AA:BB:CC:DD:EE:02",
    )
    editor = UserFactory()
    TournamentMembershipFactory(
        user=editor, tournament=tournament, role=TournamentMembership.Role.EDITOR
    )
    token, raw = MatchCapabilityToken.mint(
        match=match, created_by=editor, ttl=dt.timedelta(hours=3)
    )
    return match, raw, home_module, away_module


def test_actual_modules_updates_existing_comm_module_after_score_commit(client):
    match, raw, home_module, _away_module = _inspection_match_with_modules()
    resp = _post(
        client,
        raw,
        {
            "home_goals": 2,
            "away_goals": 1,
            "version": match.version,
            "idempotency_key": "k1",
            "actual_modules": {
                "home": [{"robot": 1, "mac": "AA:BB:CC:DD:EF:01", "connected": True}],
                "away": [],
            },
        },
    )
    assert resp.status_code == 200
    assert resp.json()["ok"] is True
    home_module.refresh_from_db()
    assert home_module.mac_address == "AA:BB:CC:DD:EF:01"


def test_actual_modules_empty_mac_does_not_clear_existing_module(client):
    match, raw, home_module, _away_module = _inspection_match_with_modules()
    resp = _post(
        client,
        raw,
        {
            "home_goals": 2,
            "away_goals": 1,
            "version": match.version,
            "idempotency_key": "k1",
            "actual_modules": {
                "home": [{"robot": 1, "mac": "", "connected": False}],
                "away": [],
            },
        },
    )
    assert resp.status_code == 200
    home_module.refresh_from_db()
    assert home_module.mac_address == "AA:BB:CC:DD:EE:01"
```

- [ ] **Step 2: Run tests to verify they fail**

Run:

```bash
pytest soccer/tests/test_api_match_result.py::test_actual_modules_updates_existing_comm_module_after_score_commit soccer/tests/test_api_match_result.py::test_actual_modules_empty_mac_does_not_clear_existing_module -q
```

Expected:

- Update test fails because `home_module.mac_address` remains `AA:BB:CC:DD:EE:01`.
- Empty MAC test may pass before implementation; keep it as a regression.

- [ ] **Step 3: Implement recording return shape and reconciliation helpers**

In `MatchResultAPIView._record`, return the created or existing submission:

```python
existing = ResultSubmission.objects.filter(token=token, idempotency_key=idem).first()
if existing is not None:
    return existing.response_status, existing.response_body, existing
```

When creating:

```python
submission = ResultSubmission.objects.create(
    token=token,
    idempotency_key=idem,
    request_hash=req_hash,
    response_status=status,
    response_body=out,
)
```

and return:

```python
return status, out, submission
```

Update all call sites from `recorded[1]` / `recorded[0]` to the same indices; no response shape changes are needed.

Add helper functions below `_team_module_macs()`:

```python
def _log_reconciliation(reason, match, side, team=None, robot=None, old_mac=None, new_mac=None, connected=None):
    logger.info(
        "actual_modules reconciliation %s",
        reason,
        extra={
            "reason": reason,
            "match_id": match.pk,
            "match_code": match.code,
            "side": side,
            "team_id": getattr(team, "pk", None),
            "robot": robot,
            "old_mac": old_mac,
            "new_mac": new_mac,
            "connected": connected,
        },
    )


def _other_module_uses_mac(module, reported_mac):
    return Module.objects.filter(
        tournament=module.tournament,
        mac_address=reported_mac,
    ).exclude(pk=module.pk).exists()


def _reconcile_actual_modules(match, submission, actual_modules):
    sides = (
        ("home", match.home_team if match.home_team_id else None, actual_modules.get("home", [])),
        ("away", match.away_team if match.away_team_id else None, actual_modules.get("away", [])),
    )
    for side, team, rows in sides:
        _reconcile_side_modules(match, submission, side, team, rows)


def _reconcile_side_modules(match, submission, side, team, rows):
    if not rows:
        return
    if team is None:
        for row in rows:
            _log_reconciliation(
                "skipped_missing_team",
                match,
                side,
                robot=row.get("robot"),
                new_mac=row.get("mac"),
                connected=row.get("connected"),
            )
        return
    profile = getattr(team.league, "inspection_profile", None)
    if profile is None:
        for row in rows:
            _log_reconciliation(
                "skipped_no_profile",
                match,
                side,
                team=team,
                robot=row.get("robot"),
                new_mac=row.get("mac"),
                connected=row.get("connected"),
            )
        return
    for row in rows:
        robot_number = row["robot"]
        reported_mac = row["mac"]
        connected = row["connected"]
        if robot_number < 1 or robot_number > profile.robots_per_team:
            _log_reconciliation("skipped_unfielded_robot", match, side, team, robot_number, new_mac=reported_mac, connected=connected)
            continue
        if not reported_mac:
            _log_reconciliation("skipped_empty_mac", match, side, team, robot_number, new_mac=reported_mac, connected=connected)
            continue
        try:
            reported_mac = normalize_mac(reported_mac)
        except (TypeError, ValueError, ValidationError):
            _log_reconciliation("skipped_invalid_mac", match, side, team, robot_number, new_mac=reported_mac, connected=connected)
            continue
        robot = Robot.objects.filter(team=team, number=robot_number).first()
        if robot is None:
            _log_reconciliation("skipped_missing_robot", match, side, team, robot_number, new_mac=reported_mac, connected=connected)
            continue
        modules = list(Module.objects.filter(robot=robot, module_type="comm").order_by("pk"))
        if len(modules) == 0:
            _log_reconciliation("skipped_no_module", match, side, team, robot_number, new_mac=reported_mac, connected=connected)
            continue
        if len(modules) > 1:
            _log_reconciliation("skipped_ambiguous_module", match, side, team, robot_number, new_mac=reported_mac, connected=connected)
            continue
        module = modules[0]
        old_mac = module.mac_address
        if old_mac == reported_mac:
            _log_reconciliation("skipped_unchanged", match, side, team, robot_number, old_mac=old_mac, new_mac=reported_mac, connected=connected)
            continue
        if _other_module_uses_mac(module, reported_mac):
            _log_reconciliation("skipped_duplicate_mac", match, side, team, robot_number, old_mac=old_mac, new_mac=reported_mac, connected=connected)
            continue
        module.mac_address = reported_mac
        try:
            module.save(update_fields=["mac_address", "updated_at"])
        except (IntegrityError, ValidationError):
            _log_reconciliation("skipped_save_error", match, side, team, robot_number, old_mac=old_mac, new_mac=reported_mac, connected=connected)
            continue
        _log_reconciliation("applied", match, side, team, robot_number, old_mac=old_mac, new_mac=reported_mac, connected=connected)
```

After successful `_record()` in the normal success path:

```python
if recorded is not None:
    if actual_modules_present:
        _reconcile_actual_modules(match, recorded[2], actual_modules)
    return JsonResponse(recorded[1], status=recorded[0])
```

Do the same in the recognized own-write recovery path.

Do not call reconciliation in the `prior is not None` replay branches.

- [ ] **Step 4: Run tests to verify Task 2 passes**

Run:

```bash
pytest soccer/tests/test_api_match_result.py::test_actual_modules_updates_existing_comm_module_after_score_commit soccer/tests/test_api_match_result.py::test_actual_modules_empty_mac_does_not_clear_existing_module -q
```

Expected: both pass.

- [ ] **Step 5: Commit Task 2**

```bash
git add soccer/api/views.py soccer/tests/test_api_match_result.py
git commit -F - <<'EOF'
feat: reconcile reported module MACs

Previously result submissions could carry the app's actual module list but
nothing updated the scoreboard inventory. This commit applies only safe,
unambiguous comm-module MAC changes after the score write is accepted.

- Return the stored ResultSubmission from the recording path
- Add non-fatal per-row reconciliation helpers and logging
- Cover safe updates and empty-MAC no-op behavior
EOF
```

---

### Task 3: Add non-fatal skip coverage and no-replay reconciliation

**Files:**
- Modify: `soccer/api/views.py`
- Test: `soccer/tests/test_api_match_result.py`

**Interfaces:**
- Consumes: reconciliation helpers from Task 2.
- Produces: verified behavior for duplicate MACs, malformed reports, ambiguous/missing module rows, and replay no-op.

- [ ] **Step 1: Write failing skip/replay tests**

Add tests:

```python
def test_actual_modules_duplicate_mac_is_nonfatal_skip(client):
    match, raw, home_module, away_module = _inspection_match_with_modules()
    resp = _post(
        client,
        raw,
        {
            "home_goals": 2,
            "away_goals": 1,
            "version": match.version,
            "idempotency_key": "k1",
            "actual_modules": {
                "home": [{"robot": 1, "mac": away_module.mac_address, "connected": True}],
                "away": [],
            },
        },
    )
    assert resp.status_code == 200
    home_module.refresh_from_db()
    away_module.refresh_from_db()
    assert home_module.mac_address == "AA:BB:CC:DD:EE:01"
    assert away_module.mac_address == "AA:BB:CC:DD:EE:02"


def test_actual_modules_replay_does_not_reconcile_new_body(client):
    match, raw, home_module, _away_module = _inspection_match_with_modules()
    body = {
        "home_goals": 2,
        "away_goals": 1,
        "version": match.version,
        "idempotency_key": "k1",
        "actual_modules": {
            "home": [{"robot": 1, "mac": "AA:BB:CC:DD:EF:01", "connected": True}],
            "away": [],
        },
    }
    first = _post(client, raw, body)
    assert first.status_code == 200
    home_module.refresh_from_db()
    assert home_module.mac_address == "AA:BB:CC:DD:EF:01"

    # Simulate an operator fixing the module after the first accepted write.
    home_module.mac_address = "AA:BB:CC:DD:EF:02"
    home_module.save(update_fields=["mac_address", "updated_at"])

    replay = _post(client, raw, body)
    assert replay.status_code == 200
    home_module.refresh_from_db()
    assert home_module.mac_address == "AA:BB:CC:DD:EF:02"


def test_actual_modules_missing_and_ambiguous_modules_are_nonfatal(client):
    match, raw, home_module, _away_module = _inspection_match_with_modules()
    # Robot 2 exists because the profile fields two robots, but it has no module.
    RobotFactory(team=match.home_team, number=2)
    ModuleFactory(
        tournament=match.stage.league.tournament,
        robot=home_module.robot,
        mac_address="AA:BB:CC:DD:EE:03",
    )
    resp = _post(
        client,
        raw,
        {
            "home_goals": 2,
            "away_goals": 1,
            "version": match.version,
            "idempotency_key": "k1",
            "actual_modules": {
                "home": [
                    {"robot": 1, "mac": "AA:BB:CC:DD:EF:01", "connected": True},
                    {"robot": 2, "mac": "AA:BB:CC:DD:EF:02", "connected": False},
                    {"robot": 3, "mac": "AA:BB:CC:DD:EF:03", "connected": False},
                ],
                "away": [],
            },
        },
    )
    assert resp.status_code == 200
    home_module.refresh_from_db()
    assert home_module.mac_address == "AA:BB:CC:DD:EE:01"


def test_actual_modules_reconciliation_exception_still_returns_success(client, monkeypatch):
    import soccer.api.views as api_views

    match, raw, home_module, _away_module = _inspection_match_with_modules()

    def crash(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(api_views, "_reconcile_actual_modules", crash)
    resp = _post(
        client,
        raw,
        {
            "home_goals": 2,
            "away_goals": 1,
            "version": match.version,
            "idempotency_key": "k1",
            "actual_modules": {
                "home": [{"robot": 1, "mac": "AA:BB:CC:DD:EF:01", "connected": True}],
                "away": [],
            },
        },
    )

    assert resp.status_code == 200
    assert resp.json()["ok"] is True
    home_module.refresh_from_db()
    assert home_module.mac_address == "AA:BB:CC:DD:EE:01"
```

- [ ] **Step 2: Run tests to verify failures**

Run:

```bash
pytest soccer/tests/test_api_match_result.py::test_actual_modules_duplicate_mac_is_nonfatal_skip soccer/tests/test_api_match_result.py::test_actual_modules_replay_does_not_reconcile_new_body soccer/tests/test_api_match_result.py::test_actual_modules_missing_and_ambiguous_modules_are_nonfatal soccer/tests/test_api_match_result.py::test_actual_modules_reconciliation_exception_still_returns_success -q
```

Expected:

- Duplicate and ambiguous tests should pass if Task 2 already implemented skip logic correctly.
- Replay test must fail if reconciliation is accidentally run on replay; if it passes, it confirms the Task 2 call placement is correct.
- Reconciliation-exception test fails with `500` until reconciliation calls are wrapped so unexpected reconciliation crashes are logged and swallowed after the score has been recorded.

- [ ] **Step 3: Fix any replay or skip defects**

If replay reconciles again, ensure both `prior is not None` branches return before `_reconcile_actual_modules()`:

```python
if prior is not None:
    if not _is_replay(prior, req_hash, legacy_hash, confirmations_absent):
        return JsonResponse({"ok": False, "reason": "idempotency_key_reused"}, status=409)
    return JsonResponse(prior.response_body, status=prior.response_status)
```

If duplicate skip fails due case-sensitivity, normalize before duplicate lookup:

```python
reported_mac = normalize_mac(reported_mac)
```

and keep using exact `mac_address=reported_mac` because `Module.save()` stores normalized uppercase colon-separated MACs.

If ambiguous skip applies anyway, ensure modules are materialized and counted before picking one:

```python
modules = list(Module.objects.filter(robot=robot, module_type="comm").order_by("pk"))
if len(modules) != 1:
    reason = "skipped_no_module" if not modules else "skipped_ambiguous_module"
    _log_reconciliation(reason, match, side, team, robot_number, new_mac=reported_mac, connected=connected)
    continue
```

If an unexpected reconciliation exception turns an accepted result into a 500, wrap the two `_reconcile_actual_modules(...)` call sites with a helper:

```python
def _try_reconcile_actual_modules(match, submission, actual_modules):
    try:
        _reconcile_actual_modules(match, submission, actual_modules)
    except Exception:
        logger.exception(
            "actual_modules reconciliation failed",
            extra={
                "reason": "skipped_reconciliation_exception",
                "match_id": match.pk,
                "match_code": match.code,
                "submission_id": submission.pk,
            },
        )
```

Then call `_try_reconcile_actual_modules(...)` instead of `_reconcile_actual_modules(...)` in the CAS-success and recognized-own-write recovery paths. Keep the direct `_reconcile_actual_modules` helper available for unit-level monkeypatching and for normal control flow inside the wrapper.

- [ ] **Step 4: Run tests to verify Task 3 passes**

Run:

```bash
pytest soccer/tests/test_api_match_result.py::test_actual_modules_duplicate_mac_is_nonfatal_skip soccer/tests/test_api_match_result.py::test_actual_modules_replay_does_not_reconcile_new_body soccer/tests/test_api_match_result.py::test_actual_modules_missing_and_ambiguous_modules_are_nonfatal soccer/tests/test_api_match_result.py::test_actual_modules_reconciliation_exception_still_returns_success -q
```

Expected: all selected tests pass.

- [ ] **Step 5: Commit Task 3**

```bash
git add soccer/api/views.py soccer/tests/test_api_match_result.py
git commit -F - <<'EOF'
test: cover nonfatal module reconciliation skips

Previously the module reconciliation path lacked regression coverage for
unsafe rows and replay behavior. This commit locks down that bad module
data never endangers or re-runs a valid score submission.

- Cover duplicate MAC, ambiguous module, missing module, and unfielded rows
- Assert existing idempotent replays do not reconcile a second time
- Keep every skip non-fatal to the result response
EOF
```

---

### Task 4: Add later-played-match stale guard

**Files:**
- Modify: `soccer/api/views.py`
- Test: `soccer/tests/test_api_match_result.py`

**Interfaces:**
- Consumes: `_reconcile_side_modules(...)` from Task 2.
- Produces: `_has_later_team_submission(team, current_match) -> bool`.
- Produces: `_match_order_filter_for_later(current_match) -> Q` or equivalent inline query logic.

- [ ] **Step 1: Write failing stale-guard test**

Add test:

```python
def test_actual_modules_skips_stale_report_when_later_played_match_already_submitted(client):
    match, raw, home_module, _away_module = _inspection_match_with_modules()
    later_match = MatchFactory(
        stage=match.stage,
        home_team=match.home_team,
        away_team=TeamFactory(league=match.stage.league),
        sequence=match.sequence + 1,
        scheduled_start=(match.scheduled_start + dt.timedelta(hours=1)) if match.scheduled_start else None,
        status=Match.Status.SCHEDULED,
    )
    editor = UserFactory()
    TournamentMembershipFactory(
        user=editor,
        tournament=match.stage.league.tournament,
        role=TournamentMembership.Role.EDITOR,
    )
    later_token, _later_raw = MatchCapabilityToken.mint(
        match=later_match, created_by=editor, ttl=dt.timedelta(hours=3)
    )
    ResultSubmission.objects.create(
        token=later_token,
        idempotency_key="later",
        request_hash="later-hash",
        response_status=200,
        response_body={"ok": True},
    )

    resp = _post(
        client,
        raw,
        {
            "home_goals": 2,
            "away_goals": 1,
            "version": match.version,
            "idempotency_key": "k1",
            "actual_modules": {
                "home": [{"robot": 1, "mac": "AA:BB:CC:DD:EF:01", "connected": True}],
                "away": [],
            },
        },
    )
    assert resp.status_code == 200
    home_module.refresh_from_db()
    assert home_module.mac_address == "AA:BB:CC:DD:EE:01"
```

- [ ] **Step 2: Run test to verify it fails**

Run:

```bash
pytest soccer/tests/test_api_match_result.py::test_actual_modules_skips_stale_report_when_later_played_match_already_submitted -q
```

Expected: fails because `home_module.mac_address` changes to `AA:BB:CC:DD:EF:01`.

- [ ] **Step 3: Implement match-order stale guard**

Add helper near reconciliation helpers:

```python
def _has_later_team_submission(team, current_match):
    team_filter = Q(token__match__home_team=team) | Q(token__match__away_team=team)
    other_match_filter = ~Q(token__match=current_match)
    if current_match.scheduled_start is not None:
        later_filter = Q(token__match__scheduled_start__gt=current_match.scheduled_start)
        # Matches without scheduled_start cannot be proven later by time; fall
        # back to fixture order for those rows.
        later_filter |= Q(
            token__match__scheduled_start__isnull=True,
            token__match__stage__order__gt=current_match.stage.order,
        )
        later_filter |= Q(
            token__match__scheduled_start__isnull=True,
            token__match__stage=current_match.stage,
            token__match__sequence__gt=current_match.sequence,
        )
        later_filter |= Q(
            token__match__scheduled_start__isnull=True,
            token__match__stage=current_match.stage,
            token__match__sequence=current_match.sequence,
            token__match__pk__gt=current_match.pk,
        )
    else:
        later_filter = Q(token__match__stage__order__gt=current_match.stage.order)
        later_filter |= Q(
            token__match__stage=current_match.stage,
            token__match__sequence__gt=current_match.sequence,
        )
        later_filter |= Q(
            token__match__stage=current_match.stage,
            token__match__sequence=current_match.sequence,
            token__match__pk__gt=current_match.pk,
        )
    return ResultSubmission.objects.filter(team_filter & other_match_filter & later_filter).exists()
```

At the top of `_reconcile_side_modules`, after `team is None` handling and before profile checks:

```python
if _has_later_team_submission(team, match):
    for row in rows:
        _log_reconciliation(
            "skipped_stale_report",
            match,
            side,
            team=team,
            robot=row.get("robot"),
            new_mac=row.get("mac"),
            connected=row.get("connected"),
        )
    return
```

- [ ] **Step 4: Run stale-guard test**

Run:

```bash
pytest soccer/tests/test_api_match_result.py::test_actual_modules_skips_stale_report_when_later_played_match_already_submitted -q
```

Expected: pass.

- [ ] **Step 5: Commit Task 4**

```bash
git add soccer/api/views.py soccer/tests/test_api_match_result.py
git commit -F - <<'EOF'
fix: skip stale actual module reports

Previously a delayed retry from an earlier match could overwrite a module
MAC learned from a later match. This commit keys staleness to match play
order instead of result arrival time.

- Detect later accepted submissions involving the same team
- Skip side reconciliation when newer match reality already exists
- Cover delayed earlier-match retry behavior
EOF
```

---

### Task 5: Focused verification and cleanup

**Files:**
- Modify: `soccer/api/views.py` only if cleanup is needed.
- Test: `soccer/tests/test_api_match_result.py` only if cleanup is needed.

**Interfaces:**
- Consumes all prior tasks.
- Produces verified focused test suite for issue #72.

- [ ] **Step 1: Run focused result API tests**

Run:

```bash
pytest soccer/tests/test_api_match_result.py -q
```

Expected: all tests in `soccer/tests/test_api_match_result.py` pass.

- [ ] **Step 2: Run adjacent module-read tests**

Run:

```bash
pytest soccer/tests/test_api_match_detail.py::test_match_detail_returns_module_macs_indexed_by_robot soccer/tests/test_api_match_detail.py::test_match_detail_excludes_non_comm_and_surplus_robot_modules -q
```

Expected: both pass. These guard the read-path mapping that `actual_modules.robot` mirrors.

- [ ] **Step 3: Inspect logs/formatting-sensitive code manually**

Check `soccer/api/views.py` for these exact invariants:

```python
# Omitted key does not enter hash payload.
if actual_modules_present:
    payload["actual_modules"] = actual_modules or {"home": [], "away": []}

# Replays return before reconciliation.
if prior is not None:
    ...
    return JsonResponse(prior.response_body, status=prior.response_status)

# Reconciliation runs only after _record() returns a submission.
if recorded is not None:
    if actual_modules_present:
        _reconcile_actual_modules(match, recorded[2], actual_modules)
    return JsonResponse(recorded[1], status=recorded[0])
```

- [ ] **Step 4: Run final focused verification**

Run:

```bash
pytest soccer/tests/test_api_match_result.py soccer/tests/test_api_match_detail.py -q
```

Expected: both files pass.

- [ ] **Step 5: Commit cleanup if changes were needed**

If Step 3 required code/test edits, commit them:

```bash
git add soccer/api/views.py soccer/tests/test_api_match_result.py
git commit -F - <<'EOF'
refactor: tidy actual module reconciliation

Previously the issue 72 implementation was functionally complete but had
minor readability gaps after the red-green cycles. This commit keeps the
same behavior while making the reconciliation flow easier to audit.

- Keep hash, replay, and reconciliation gates explicit
- Preserve focused tests for the result and module read APIs
EOF
```

If no changes were needed, do not create an empty commit.

---

## Self-Review

**Spec coverage:**
- Payload shape and tolerant parsing: Task 1.
- Omitted-key hash compatibility: Task 1.
- Present-key idempotency reuse: Task 1.
- Safe auto-apply: Task 2.
- Empty MAC/no clearing: Task 2.
- Duplicate, ambiguous, missing, and unfielded non-fatal skips: Task 3.
- No replay reconciliation: Task 3.
- Later-played-match stale guard: Task 4.
- Focused verification: Task 5.

**Placeholder scan:** no task contains open-ended `TODO`, `TBD`, `implement later`, or unspecified tests. Each behavior has concrete code snippets and commands.

**Type consistency:** `_canonical_actual_modules()` returns `(present, rows)`, `_request_hash()` consumes `actual_modules_present` and `actual_modules`, `_record()` returns `(status, body, submission)`, and `_reconcile_actual_modules(match, submission, actual_modules)` consumes the same canonical row shape throughout Tasks 1–4.
