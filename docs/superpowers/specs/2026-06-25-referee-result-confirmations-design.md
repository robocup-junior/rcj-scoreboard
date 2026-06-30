# Per-team confirmation fields on the referee result endpoint

GitHub issue: robocup-junior/rcj-scoreboard#81

## Problem

`POST /api/v1/soccer/match/result/` (`MatchResultAPIView` in
`soccer/api/views.py`) accepts `home_goals`, `away_goals`, `version`,
`idempotency_key`, and `comment`. The RefMate referee app needs to record,
per match, whether each team agreed with the result.

Confirmation is **optional**: a team that disagrees is submitted unconfirmed,
with the referee's note carried in `comment`.

## Key constraint: the endpoint is single-use

The capability token backing this endpoint is consumed (`consumed_at` set) on
the first successful submit. A later submit with a *new* `idempotency_key` is
refused with `409 consumed` (`views.py` consumed-token check). Therefore the
issue's "team confirms *after* an initial submit, app resubmits" flow cannot
re-enter this endpoint at all. Confirmations must travel **in the single
submission** the referee makes.

This makes the idempotency-hash decision purely about retry semantics, not
about supporting confirmation-only updates (which single-use already forecloses).

## Design

### Data model

Add two fields to `Match` (alongside `comment`):

- `home_confirmed = models.BooleanField(default=False)`
- `away_confirmed = models.BooleanField(default=False)`

One migration. No DB constraints — these are free-standing booleans valid in
any match state. Existing rows default to `False`.

### Request validation (`MatchResultAPIView.post`)

Mirror the existing `comment` validation block:

- Read `body.get("home_confirmed", False)` and `body.get("away_confirmed", False)`.
- `None` or absent → `False`.
- Anything that is not a Python `bool` → `422`, with
  `errors["home_confirmed"] = ["must be a boolean"]` (and likewise for away).
- Use strict `isinstance(value, bool)`, so JSON `true`/`false` is the only
  accepted form. `0`, `1`, `"true"`, `[]`, `{}` are all rejected — matching the
  strictness already applied to `comment`.

### Idempotency hash

Extend `_request_hash` to include both flags in the sorted-keys JSON blob:

```python
def _request_hash(home, away, comment, home_confirmed, away_confirmed):
    blob = json.dumps(
        {
            "home_goals": home,
            "away_goals": away,
            "comment": comment,
            "home_confirmed": home_confirmed,
            "away_confirmed": away_confirmed,
        },
        sort_keys=True,
    )
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()
```

- An identical retry (same key, same flags) replays the stored `200`.
- A same-key submit with *different* flags yields `409 idempotency_key_reused`
  — moot under single-use, but consistent with the existing contract.
- `request_hash` is only ever compared against rows written by this same code,
  so changing the hash shape introduces no cross-version mismatch.

### Persistence

Add `home_confirmed` and `away_confirmed` to the `payload` dict committed via
`commit_match_result_cas`. They flow to the model the same way `comment` and
`reported_by` already do, and are added to `MATCH_RESULT_AUDIT_FIELDS` so the
auditlog diff records confirmation changes (the CAS writes via
`QuerySet.update()`, so the explicit snapshot is the only audit source).

The crash-recovery "recognize our own committed-but-unrecorded write" block
**must** compare both confirmation flags (alongside goals + comment + reporter).
Because the flags are part of the request hash, a same-key retry with flipped
flags is a *different* submission; without the comparison it would be falsely
replayed as our write and return the stored (stale) flags with a 200. Absent/
None normalize to `False`, so a legitimate same-payload retry still recovers.

### Confirmation-clearing invariant

`home_confirmed`/`away_confirmed` describe agreement with one specific referee
submission, so any path that **replaces or clears** a match result must reset
both to `False`:

- `reopen_match` (result reset back to SCHEDULED),
- `MatchEditView._build_payload` and `MatchResultJSONView._build_completion_payload`
  (host enters/amends a result by hand; the host UI does not collect the flags).

Only the referee API endpoint sets them `True`. There is no host-side read or
edit control for the flags in v1 (API-write + RefMate-read by design).

### Response (`_success_body`)

Add `home_confirmed` and `away_confirmed` (read from `match`) so the app can
reflect the stored values.

## Acceptance criteria

- Payload with the two booleans is accepted and stored.
- Absent → `False`; non-bool → `422`.
- Existing clients (no confirmation fields) keep working unchanged.
- Identical retry (same key, same flags) replays the stored response.
- Tests added in `soccer/tests/test_api_match_result.py`.

## Implementation notes / things to verify

- Confirm `shadow_validate_match_payload` and `commit_match_result_cas` pass
  arbitrary payload keys straight through to the model (expected — `comment`
  and `reported_by` already do).
- Confirm no `Match` model `clean`/constraint logic objects to the new fields
  in any state.
